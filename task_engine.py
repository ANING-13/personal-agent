# -*- coding: utf-8 -*-
"""多轮任务引擎：槽位收集 → DAG 执行 → 写操作人工确认。

为什么需要这一层：
  · 普通 Agent 是「一问一答 + 工具调用」，缺参数时只能靠模型自由发挥；
  · 真实任务经常要跨多轮补信息（时间、对象、内容），并且步骤之间有依赖；
  · 写操作（建提醒、改长期记忆）不能模型说写就写，必须停下来等用户确认。

本模块把这类任务显式建模：
  slots: 必填槽位；缺什么就问什么，答案跨轮保存在 SQLite。
  dag:   步骤 + 依赖关系；只有依赖完成的步骤才会执行。
  confirm: requires_confirmation 的步骤执行前会挂起，生成 pending_action；
           用户确认后才真正写库。任务状态 + task_id 唯一约束一起兜住幂等。

任务类型（可扩展）：
  · create_reminder   建提醒（写）
  · save_preference   记住用户偏好（写，写入 memory_store）
  · weekly_digest     本周个人数据周报（只读，多条查询组成 DAG）

解析器是规则式的，不依赖 LLM：离线可测、行为确定。自然语言时间只覆盖常见说法，
解析不了就明确反问，不猜——这比「猜错时间还写进库」安全。
"""
from __future__ import annotations

import ast
import json
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta

import core
from memory_store import PreferenceStore, get_default_store

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_path(env_name: str, default_name: str) -> str:
    value = os.environ.get(env_name)
    if not value:
        return os.path.join(_BASE_DIR, default_name)
    return value if os.path.isabs(value) else os.path.join(_BASE_DIR, value)


TASK_DB_PATH = _resolve_path("TASK_DB_PATH", "tasks.sqlite")

# —— 任务状态 ——
COLLECTING = "collecting"
RUNNING = "running"
AWAITING = "awaiting_confirmation"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
ACTIVE_STATUSES = (COLLECTING, RUNNING, AWAITING)

# —— 步骤状态 ——
STEP_PENDING = "pending"
STEP_DONE = "done"
STEP_FAILED = "failed"

_WEEKDAY_CN = "一二三四五六日"


# ---------------------------------------------------------------- 任务定义

@dataclass(frozen=True)
class SlotSpec:
    name: str
    label: str
    question: str


@dataclass(frozen=True)
class StepSpec:
    id: str
    label: str
    depends_on: tuple[str, ...] = ()
    requires_confirmation: bool = False


@dataclass(frozen=True)
class TaskSpec:
    kind: str
    title: str
    slots: tuple[SlotSpec, ...]
    steps: tuple[StepSpec, ...]


TASK_SPECS: dict[str, TaskSpec] = {
    "create_reminder": TaskSpec(
        kind="create_reminder",
        title="创建提醒",
        slots=(
            SlotSpec("content", "提醒内容", "要提醒你做什么？"),
            SlotSpec("when", "提醒时间", "什么时候提醒你？（例如：明天下午3点 / 周五上午10点）"),
        ),
        steps=(
            StepSpec("normalize_time", "解析并校验提醒时间"),
            StepSpec("preview", "生成提醒预览", ("normalize_time",)),
            StepSpec("commit", "写入提醒列表", ("preview",), requires_confirmation=True),
        ),
    ),
    "save_preference": TaskSpec(
        kind="save_preference",
        title="记住偏好",
        slots=(
            SlotSpec("topic", "偏好类别", "这是关于哪方面的偏好？（音乐 / 作息 / 沟通方式…）"),
            SlotSpec("preference", "偏好内容", "具体想让我记住什么？"),
        ),
        steps=(
            StepSpec("normalize", "整理偏好"),
            StepSpec("preview", "预览将写入的长期记忆", ("normalize",)),
            StepSpec("commit", "写入长期记忆", ("preview",), requires_confirmation=True),
        ),
    ),
    "weekly_digest": TaskSpec(
        kind="weekly_digest",
        title="本周个人数据周报",
        slots=(),
        steps=(
            # 三个根节点互不依赖，构成 DAG 的并行分支；compose 等它们全部完成。
            StepSpec("top_songs", "查询累计听歌 Top 5"),
            StepSpec("recent_songs", "查询本周听歌 Top 5"),
            StepSpec("recent_chats", "查询最近聊天对象"),
            StepSpec("compose", "汇总周报", ("top_songs", "recent_songs", "recent_chats")),
        ),
    ),
}


@dataclass
class TaskTurn:
    """一次消息处理的结果。task 为 None 表示「不是任务，交给普通 Agent」。"""
    task: dict | None
    reply: str


# ---------------------------------------------------------------- 时间解析

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_NUM = "零〇一二两三四五六七八九十"


def _cn_number(text: str) -> int | None:
    text = (text or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if left and left not in _CN_DIGITS:
            return None
        if right and right not in _CN_DIGITS:
            return None
        return tens * 10 + ones
    if len(text) == 1:
        return _CN_DIGITS.get(text)
    return None


def _merge_spans(spans):
    out = []
    for start, end in sorted(set(spans)):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return tuple(out)


def _strip_spans(text: str, spans) -> str:
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + " " + text[end:]
    return text


_DATE_REL = re.compile(r"(大后天|后天|明天|今天)")
_DATE_EVENING = re.compile(r"(今晚|明晚)")
_WEEKDAY_RE = re.compile(r"(?<!每)(下)?(?:周|星期|礼拜)([一二三四五六日天])")
_MONTH_DAY_RE = re.compile(r"(\d{1,2})月(\d{1,2})[日号]?")
_DAYS_AFTER_RE = re.compile(rf"(\d{{1,2}}|[{_CN_NUM}]+)\s*天后")
_DAILY_RE = re.compile(r"(每天|每日|每晚|每早)")
_WEEKLY_RE = re.compile(rf"每周\s*([{_WEEKDAY_CN}]?)")

_PERIODS = r"凌晨|早上|早晨|早|上午|中午|下午|傍晚|晚上|晚|今晚|明晚"
_CLOCK_RE = re.compile(
    rf"(?P<period>{_PERIODS})?\s*"
    rf"(?P<hour>\d{{1,2}}|[{_CN_NUM}]+)\s*[点:：时]\s*"
    rf"(?P<minute>半|一刻|三刻|\d{{1,2}}\s*分?|[{_CN_NUM}]+\s*分?)?"
)
_PERIOD_ONLY_RE = re.compile(rf"(?P<period>{_PERIODS})")


@dataclass(frozen=True)
class DateInfo:
    value: object                 # datetime.date
    recurrence: str | None
    evening_hint: bool
    weekday_based: bool
    spans: tuple
    matched: tuple


@dataclass(frozen=True)
class ClockInfo:
    hour: int
    minute: int
    spans: tuple
    ambiguous: bool = False


@dataclass(frozen=True)
class ParsedTime:
    dt: datetime
    recurrence: str | None
    spans: tuple
    label: str


def _parse_date(text: str, now: datetime) -> DateInfo | None:
    spans, matched = [], []
    date_value = None
    recurrence = None
    evening_hint = False
    weekday_based = False

    # 每周 / 每天 先匹配，否则「每周一」会被当成普通「周一」
    m = _WEEKLY_RE.search(text)
    if m:
        wd_text = m.group(1)
        if wd_text:
            target = _WEEKDAY_CN.index("日" if wd_text == "天" else wd_text)
            delta = (target - now.weekday()) % 7
            date_value = (now + timedelta(days=delta)).date()
        else:
            date_value = now.date()
        recurrence = "weekly"
        spans.append(m.span())
        matched.append(m.group(0))
    else:
        m = _DAILY_RE.search(text)
        if m:
            date_value = now.date()
            recurrence = "daily"
            evening_hint = m.group(0) == "每晚"
            spans.append(m.span())
            matched.append(m.group(0))

    if date_value is None:
        m = _DATE_REL.search(text)
        if m:
            offset = {"今天": 0, "明天": 1, "后天": 2, "大后天": 3}[m.group(1)]
            date_value = (now + timedelta(days=offset)).date()
            spans.append(m.span())
            matched.append(m.group(0))

    m = _DATE_EVENING.search(text)
    if m:
        offset = 0 if m.group(1) == "今晚" else 1
        if date_value is None:
            date_value = (now + timedelta(days=offset)).date()
        evening_hint = True
        spans.append(m.span())
        matched.append(m.group(0))

    if date_value is None:
        m = _WEEKDAY_RE.search(text)
        if m:
            target = _WEEKDAY_CN.index("日" if m.group(2) == "天" else m.group(2))
            delta = (target - now.weekday()) % 7
            if m.group(1) == "下" and delta == 0:
                delta = 7
            date_value = (now + timedelta(days=delta)).date()
            weekday_based = True
            spans.append(m.span())
            matched.append(m.group(0))

    if date_value is None:
        m = _MONTH_DAY_RE.search(text)
        if m:
            month, day = int(m.group(1)), int(m.group(2))
            if 1 <= month <= 12 and 1 <= day <= 31:
                year = now.year
                try:
                    candidate = now.replace(year=year, month=month, day=day).date()
                except ValueError:
                    candidate = None
                if candidate is not None:
                    if candidate < now.date():
                        try:
                            candidate = candidate.replace(year=year + 1)
                        except ValueError:
                            candidate = None
                    if candidate is not None:
                        date_value = candidate
                        spans.append(m.span())
                        matched.append(m.group(0))

    if date_value is None:
        m = _DAYS_AFTER_RE.search(text)
        if m:
            days = _cn_number(m.group(1))
            if days is not None:
                date_value = (now + timedelta(days=days)).date()
                spans.append(m.span())
                matched.append(m.group(0))

    if date_value is None:
        return None
    return DateInfo(
        value=date_value,
        recurrence=recurrence,
        evening_hint=evening_hint,
        weekday_based=weekday_based,
        spans=_merge_spans(spans),
        matched=tuple(matched),
    )


def _parse_clock(text: str) -> ClockInfo | None:
    m = _CLOCK_RE.search(text)
    if m:
        hour = _cn_number(m.group("hour"))
        if hour is None or not 0 <= hour <= 23:
            return None
        minute_text = (m.group("minute") or "").strip()
        minute = 0
        if minute_text == "半":
            minute = 30
        elif minute_text == "一刻":
            minute = 15
        elif minute_text == "三刻":
            minute = 45
        elif minute_text:
            minute = _cn_number(re.sub(r"[分\s]", "", minute_text))
            if minute is None or not 0 <= minute <= 59:
                return None

        period = m.group("period") or ""
        if period in ("下午", "傍晚", "晚上", "晚", "今晚", "明晚") and hour < 12:
            hour += 12
        elif period == "中午" and hour < 11:
            hour += 12
        elif period == "凌晨" and hour == 12:
            hour = 0

        # 「一点」既可能是 1:00，也可能是「一点小事」。没有日期/时段/分钟时先不认，
        # 宁可多问一句，也不要把「提醒我一点小事」解析成凌晨 1 点。
        ambiguous = (
            (m.group("hour") or "").strip() == "一"
            and not period
            and not minute_text
        )
        return ClockInfo(hour=hour, minute=minute, spans=(m.span(),), ambiguous=ambiguous)

    m = _PERIOD_ONLY_RE.search(text)
    if m:
        period = m.group("period")
        default_hour = {
            "凌晨": 5, "早上": 8, "早晨": 8, "早": 8, "上午": 9, "中午": 12,
            "下午": 14, "傍晚": 18, "晚上": 20, "晚": 20, "今晚": 20, "明晚": 20,
        }[period]
        return ClockInfo(hour=default_hour, minute=0, spans=(m.span(),))
    return None


def _format_when(dt: datetime, recurrence: str | None) -> str:
    base = dt.strftime("%Y-%m-%d %H:%M")
    if recurrence == "daily":
        return f"每天 {dt:%H:%M}（下次 {base}）"
    if recurrence == "weekly":
        return f"每周{_WEEKDAY_CN[dt.weekday()]} {dt:%H:%M}（下次 {base}）"
    return base


def parse_time(text: str, now: datetime | None = None) -> ParsedTime | None:
    """从中文文本里解析一个时间点。解析不到返回 None（调用方负责反问）。"""
    now = (now or datetime.now()).replace(microsecond=0)
    date_info = _parse_date(text, now)
    clock_info = _parse_clock(text)
    if clock_info is not None and clock_info.ambiguous and date_info is None:
        clock_info = None
    if date_info is None and clock_info is None:
        return None

    spans = []
    if date_info:
        spans.extend(date_info.spans)
    if clock_info:
        spans.extend(clock_info.spans)

    base_date = date_info.value if date_info else now.date()
    recurrence = date_info.recurrence if date_info else None

    if clock_info is not None:
        hour, minute = clock_info.hour, clock_info.minute
    elif date_info and date_info.evening_hint:
        hour, minute = 20, 0
    else:
        hour, minute = 9, 0

    dt = datetime.combine(base_date, dtime(hour=hour, minute=minute))

    # 「今晚 8 点」：时段隐含 PM；clock 解析时没带 period 的话在这里补
    if date_info and date_info.evening_hint and clock_info is not None and hour < 12:
        dt += timedelta(hours=12)
        hour += 12

    # 只有时间没有日期：今天过了就顺延到明天
    if date_info is None and dt <= now:
        dt += timedelta(days=1)

    # 指定了星期但已经过去：按“下一个星期几”理解
    if date_info and date_info.weekday_based and recurrence is None and dt <= now:
        dt += timedelta(days=7)

    if recurrence == "daily" and dt <= now:
        dt += timedelta(days=1)
    if recurrence == "weekly" and dt <= now:
        dt += timedelta(days=7)

    # 只有日期没有时间：默认 9:00；如果“今天 9:00”已过，退到 20:00
    if date_info and clock_info is None and not date_info.evening_hint:
        if dt <= now and base_date == now.date():
            evening = dt.replace(hour=20, minute=0)
            if evening > now:
                dt = evening
                hour = 20

    return ParsedTime(
        dt=dt,
        recurrence=recurrence,
        spans=_merge_spans(spans),
        label=_format_when(dt, recurrence),
    )


# ---------------------------------------------------------------- 槽位抽取

_REMINDER_TRIGGER_RE = re.compile(
    r"(?:请|帮我|麻烦你?|你)?(?:记得)?(?:提醒我|提醒一下|设个提醒|叫我一声|叫我)"
)
_PREF_TRIGGER_RE = re.compile(
    r"^(?:请|帮我|麻烦你?)?(?:记住|记一下|记下|记着|记一笔|以后都|以后请)[:：,，\s]*"
)


def _clean_reminder_content(text: str, spans) -> str:
    t = _strip_spans(text, spans)
    t = _REMINDER_TRIGGER_RE.sub(" ", t)
    t = re.sub(r"^[\s,，。.、;；:：的要在于]+", "", t)
    t = re.sub(r"[\s,，。.、;；:：]+$", "", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _extract_preference(text: str) -> tuple[dict, str | None]:
    t = _PREF_TRIGGER_RE.sub("", text.strip()).strip()
    if not t:
        return {}, "想让我记住什么？可以说「记住：音乐偏好=睡前听安静的歌」。"

    m = re.match(r"^(?:我的)?([^=：:，,]{1,20}?)\s*(?:是|为|[:：=])\s*(.+)$", t)
    if m:
        return {"topic": m.group(1).strip(), "preference": m.group(2).strip()}, None

    m = re.match(r"^我(.{0,8}?)(?:更)?(喜欢|偏好|习惯|想要|希望|常|总是)(.+)$", t)
    if m:
        topic = m.group(1).strip() or "喜好"
        return {"topic": topic, "preference": (m.group(2) + m.group(3)).strip()}, None

    m = re.match(r"^(.{1,8}?)(要|喜欢|偏好|习惯|希望)(.+)$", t)
    if m:
        return {"topic": m.group(1).strip(), "preference": t}, None

    return {"preference": t}, None


def _missing_slots(spec: TaskSpec, slots: dict) -> list[SlotSpec]:
    return [s for s in spec.slots if not slots.get(s.name)]


def _validate_when(task: dict, now: datetime) -> str | None:
    """提醒时间必须在未来（重复任务由 parse_time 顺延到下一次）。"""
    if task["kind"] != "create_reminder":
        return None
    when = task["slots"].get("when")
    if not when or task["slots"].get("recurrence"):
        return None
    try:
        dt = datetime.fromisoformat(when)
    except ValueError:
        return "提醒时间格式不对，请重新给一个时间。"
    if dt <= now:
        return f"提醒时间 {dt:%Y-%m-%d %H:%M} 已经过去了，请换一个未来时间。"
    return None


# ---------------------------------------------------------------- 存储

class TaskStore:
    """任务 + 提醒的 SQLite 持久化。每次操作独立连接，适配 FastAPI 多线程。"""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or TASK_DB_PATH
        self._lock = threading.Lock()
        self.ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        return conn

    def ensure_schema(self):
        parent = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(parent, exist_ok=True)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS tasks (
                        task_id        TEXT PRIMARY KEY,
                        thread_id      TEXT NOT NULL,
                        kind           TEXT NOT NULL,
                        title          TEXT NOT NULL,
                        status         TEXT NOT NULL,
                        slots          TEXT NOT NULL,
                        steps          TEXT NOT NULL,
                        pending_action TEXT,
                        result         TEXT,
                        error          TEXT,
                        created_at     TEXT NOT NULL,
                        updated_at     TEXT NOT NULL
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS reminders (
                        reminder_id TEXT PRIMARY KEY,
                        task_id     TEXT UNIQUE NOT NULL,
                        thread_id   TEXT,
                        content     TEXT NOT NULL,
                        remind_at   TEXT NOT NULL,
                        recurrence  TEXT,
                        status      TEXT NOT NULL DEFAULT 'pending',
                        created_at  TEXT NOT NULL
                    )
                """)
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_tasks_thread "
                    "ON tasks(thread_id, created_at DESC)"
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict:
        task = dict(row)
        task["slots"] = json.loads(task["slots"] or "{}")
        task["steps"] = json.loads(task["steps"] or "[]")
        task["pending_action"] = json.loads(task["pending_action"]) if task["pending_action"] else None
        spec = TASK_SPECS.get(task["kind"])
        task["missing_slots"] = [s.name for s in _missing_slots(spec, task["slots"])] if spec else []
        return task

    def create(self, task: dict):
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("""
                    INSERT INTO tasks (task_id, thread_id, kind, title, status, slots,
                                       steps, pending_action, result, error,
                                       created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    task["task_id"], task["thread_id"], task["kind"], task["title"],
                    task["status"],
                    json.dumps(task["slots"], ensure_ascii=False),
                    json.dumps(task["steps"], ensure_ascii=False),
                    json.dumps(task["pending_action"], ensure_ascii=False) if task.get("pending_action") else None,
                    task.get("result"), task.get("error"),
                    task["created_at"], task["updated_at"],
                ))
                conn.commit()
            finally:
                conn.close()

    def save(self, task: dict):
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("""
                    UPDATE tasks SET status=?, slots=?, steps=?, pending_action=?,
                                     result=?, error=?, updated_at=?
                    WHERE task_id=?
                """, (
                    task["status"],
                    json.dumps(task["slots"], ensure_ascii=False),
                    json.dumps(task["steps"], ensure_ascii=False),
                    json.dumps(task["pending_action"], ensure_ascii=False) if task.get("pending_action") else None,
                    task.get("result"), task.get("error"), task["updated_at"],
                    task["task_id"],
                ))
                conn.commit()
            finally:
                conn.close()

    def get(self, task_id: str) -> dict | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            finally:
                conn.close()
        return self._row_to_task(row) if row else None

    def active_for_thread(self, thread_id: str) -> dict | None:
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    f"SELECT * FROM tasks WHERE thread_id=? AND status IN ({placeholders}) "
                    "ORDER BY created_at DESC LIMIT 1",
                    (thread_id, *ACTIVE_STATUSES),
                ).fetchone()
            finally:
                conn.close()
        return self._row_to_task(row) if row else None

    def list_for_thread(self, thread_id: str, limit: int = 20) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE thread_id=? ORDER BY created_at DESC LIMIT ?",
                    (thread_id, limit),
                ).fetchall()
            finally:
                conn.close()
        return [self._row_to_task(r) for r in rows]

    def list_all(self, limit: int = 50) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            finally:
                conn.close()
        return [self._row_to_task(r) for r in rows]

    def insert_reminder(self, task: dict):
        """按 task_id 唯一约束做幂等：同一任务确认两次也只落一条提醒。"""
        slots = task["slots"]
        now = datetime.now().replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("""
                    INSERT OR IGNORE INTO reminders
                        (reminder_id, task_id, thread_id, content, remind_at,
                         recurrence, status, created_at)
                    VALUES (?,?,?,?,?,?,?,?)
                """, (
                    uuid.uuid4().hex, task["task_id"], task["thread_id"],
                    slots["content"], slots["when"],
                    slots.get("recurrence"), "pending", now,
                ))
                conn.commit()
            finally:
                conn.close()

    def list_reminders(self, thread_id: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                if thread_id:
                    rows = conn.execute(
                        "SELECT * FROM reminders WHERE thread_id=? "
                        "ORDER BY remind_at ASC LIMIT ?", (thread_id, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM reminders ORDER BY remind_at ASC LIMIT ?", (limit,),
                    ).fetchall()
            finally:
                conn.close()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------- DAG 执行

def _step_results(task: dict) -> dict[str, str]:
    return {s["id"]: (s.get("result") or "") for s in task["steps"]}


def _literal_rows(value: str):
    try:
        rows = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return None
    return rows if isinstance(rows, list) else None


def _format_song_rows(value: str, count_label: str = "次") -> str:
    if value.startswith("[工具失败]"):
        raise RuntimeError(value)
    rows = _literal_rows(value)
    if not rows:
        return "（没有查到数据）"
    lines = []
    for i, row in enumerate(rows, 1):
        try:
            name, artists, count = row[0], row[1], row[2]
        except (TypeError, IndexError):
            return value
        lines.append(f"{i}. 《{name}》— {artists}，{count} {count_label}")
    return "\n".join(lines)


def _format_chat_rows(value: str) -> str:
    if value.startswith("[工具失败]"):
        raise RuntimeError(value)
    rows = _literal_rows(value)
    if not rows:
        return "（没有查到数据）"
    lines = []
    for i, row in enumerate(rows, 1):
        try:
            partner, count, last_time = row[0], row[1], row[2]
        except (TypeError, IndexError):
            return value
        lines.append(f"{i}. {partner}：{count} 条，最近 {last_time}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 引擎

class TaskEngine:
    def __init__(self, db_path: str | None = None,
                 memory: PreferenceStore | None = None,
                 now_fn=None):
        self.store = TaskStore(db_path)
        self.memory = memory or get_default_store()
        self.now_fn = now_fn or (lambda: datetime.now().replace(microsecond=0))

    # —— 对外入口 ——
    def handle_message(self, thread_id: str, message: str,
                       now: datetime | None = None) -> TaskTurn | None:
        """先处理进行中的任务；不是任务就返回 None，交给普通 Agent。"""
        now = now or self.now_fn()
        text = (message or "").strip()
        if not text:
            return None

        active = self.store.active_for_thread(thread_id)
        if active:
            if _is_cancel(text):
                task = self._cancel(active, now)
                return TaskTurn(task, self._reply(task))
            if active["status"] == AWAITING:
                decision = _confirmation_intent(text)
                if decision is not None:
                    task = self.confirm(active["task_id"], decision, now=now)
                    return TaskTurn(task, self._reply(task))
                return TaskTurn(active, self._reply(active))
            if active["status"] == COLLECTING:
                return self._answer_slots(active, text, now)
            task = self._advance(active, now)
            return TaskTurn(task, self._reply(task))

        # 斜杠命令只做一层转换，后面复用同一套自然语言解析
        low = text.lower()
        if low.startswith("/remind"):
            text = "提醒我" + text[len("/remind"):].lstrip()
        elif low.startswith("/remember"):
            text = "记住" + text[len("/remember"):].lstrip()
        elif low in ("/digest", "/weekly", "/周报"):
            text = "周报"

        kind = _detect_kind(text)
        if not kind:
            if low in ("/cancel", "/cancel task"):
                return TaskTurn(None, "当前没有进行中的任务。")
            return None
        return self._create_task(thread_id, kind, text, now)

    def confirm(self, task_id: str, approved: bool,
                action_id: str | None = None,
                now: datetime | None = None) -> dict:
        """确认 / 拒绝挂起的写操作。重复确认是幂等的。"""
        now = now or self.now_fn()
        task = self.store.get(task_id)
        if task is None:
            raise KeyError(task_id)
        pending = task.get("pending_action")
        # 已经完成/取消的任务重复确认是幂等的，不再校验 action_id
        if task["status"] != AWAITING:
            return task
        if action_id and (not pending or pending.get("action_id") != action_id):
            raise ConfirmationMismatch("这次确认对应的待办操作已变化，请刷新后重试。")
        if not pending:
            task["status"] = FAILED
            task["error"] = "任务在等待确认，但没有找到待确认操作。"
            task["updated_at"] = _iso(now)
            self.store.save(task)
            return task
        if not approved:
            task["status"] = CANCELLED
            task["pending_action"] = None
            task["result"] = "已取消，未执行任何写操作。"
            task["updated_at"] = _iso(now)
            self.store.save(task)
            return task
        step_id = pending["step_id"]
        task["status"] = RUNNING
        task["updated_at"] = _iso(now)
        self.store.save(task)
        return self._advance(task, now, confirmed_step=step_id)

    def cancel(self, task_id: str, now: datetime | None = None) -> dict:
        """取消一个未结束的任务（不执行任何写操作）。已结束的任务原样返回。"""
        now = now or self.now_fn()
        task = self.store.get(task_id)
        if task is None:
            raise KeyError(task_id)
        if task["status"] in (DONE, FAILED, CANCELLED):
            return task
        return self._cancel(task, now)

    def reply(self, task: dict) -> str:
        """任务状态的用户可读文案（供 API / Web 复用）。"""
        return self._reply(task)

    # —— 创建 / 补槽 ——
    def _create_task(self, thread_id: str, kind: str, text: str,
                     now: datetime) -> TaskTurn:
        spec = TASK_SPECS[kind]
        task = {
            "task_id": uuid.uuid4().hex,
            "thread_id": thread_id,
            "kind": kind,
            "title": spec.title,
            "status": COLLECTING,
            "slots": {},
            "missing_slots": [],
            "steps": [
                {
                    "id": s.id, "label": s.label, "depends_on": list(s.depends_on),
                    "requires_confirmation": s.requires_confirmation,
                    "status": STEP_PENDING, "result": None,
                }
                for s in spec.steps
            ],
            "pending_action": None,
            "result": None,
            "error": None,
            "created_at": _iso(now),
            "updated_at": _iso(now),
        }

        if kind == "create_reminder":
            parsed = parse_time(text, now)
            if parsed:
                task["slots"]["when"] = parsed.dt.isoformat(timespec="minutes")
                task["slots"]["when_label"] = parsed.label
                if parsed.recurrence:
                    task["slots"]["recurrence"] = parsed.recurrence
            content = _clean_reminder_content(text, parsed.spans if parsed else ())
            if content:
                task["slots"]["content"] = content
        elif kind == "save_preference":
            found, _ = _extract_preference(text)
            task["slots"].update({k: v for k, v in found.items() if v})

        task["missing_slots"] = [s.name for s in _missing_slots(spec, task["slots"])]
        self.store.create(task)
        return self._after_slots(task, now)

    def _answer_slots(self, task: dict, text: str, now: datetime) -> TaskTurn:
        spec = TASK_SPECS[task["kind"]]
        missing = _missing_slots(spec, task["slots"])

        if task["kind"] == "create_reminder":
            parsed = parse_time(text, now)
            clean = _clean_reminder_content(text, parsed.spans if parsed else ())

            if "when" in [s.name for s in missing]:
                if parsed:
                    if not parsed.recurrence and parsed.dt <= now:
                        return self._ask(task, now, f"提醒时间 {parsed.dt:%Y-%m-%d %H:%M} 已经过去了，请换一个未来时间。")
                    task["slots"]["when"] = parsed.dt.isoformat(timespec="minutes")
                    task["slots"]["when_label"] = parsed.label
                    if parsed.recurrence:
                        task["slots"]["recurrence"] = parsed.recurrence
                elif len(missing) == 1 or not clean:
                    return self._ask(task, now, "没听出具体时间，试试「明天下午3点」或「周五上午10点」。")

            if "content" in [s.name for s in missing] and not task["slots"].get("content"):
                if clean:
                    task["slots"]["content"] = clean
                elif text and (len(missing) == 1 or parsed is None):
                    # 用户只回了内容，例如「交简历」；如果是在只缺内容时回了时间短语，
                    # 也照原样当内容，避免反复反问同一题。
                    task["slots"]["content"] = text

        elif task["kind"] == "save_preference":
            if "topic" in [s.name for s in missing] and "preference" in [s.name for s in missing]:
                found, _ = _extract_preference(text)
                # 只回了一个短词（如「音乐」）且没有分隔符/触发词：当作类别
                short_topic = (
                    len(text.strip()) <= 6
                    and not re.search(r"[=：:，,。!！?？]", text)
                    and not _PREF_TRIGGER_RE.match(text)
                    # 「音乐偏好」是类别（动词后面没内容）；「我喜欢民谣」是完整偏好
                    and not re.search(r"(喜欢|偏好|习惯|希望|想要).+", text)
                )
                if short_topic:
                    task["slots"]["topic"] = self._clean_topic(text)
                else:
                    for k, v in found.items():
                        if v and not task["slots"].get(k):
                            task["slots"][k] = v
            elif "topic" in [s.name for s in missing]:
                task["slots"]["topic"] = self._clean_topic(text)
            elif "preference" in [s.name for s in missing] and text:
                task["slots"]["preference"] = text.strip()

        return self._after_slots(task, now)

    def _clean_topic(self, text: str) -> str:
        return re.sub(r"^(关于|是|[:：,，\s]+)|([:：,，。\s]+)$", "", text.strip())

    def _ask(self, task: dict, now: datetime, error: str | None = None) -> TaskTurn:
        task["updated_at"] = _iso(now)
        missing = _missing_slots(TASK_SPECS[task["kind"]], task["slots"])
        task["missing_slots"] = [s.name for s in missing]
        self.store.save(task)
        return TaskTurn(task, self._collecting_reply(task, missing, error=error))

    def _after_slots(self, task: dict, now: datetime) -> TaskTurn:
        spec = TASK_SPECS[task["kind"]]
        missing = _missing_slots(spec, task["slots"])
        task["missing_slots"] = [s.name for s in missing]
        if missing:
            task["updated_at"] = _iso(now)
            self.store.save(task)
            return TaskTurn(task, self._collecting_reply(task, missing))

        when_error = _validate_when(task, now)
        if when_error:
            task["slots"].pop("when", None)
            task["slots"].pop("when_label", None)
            task["slots"].pop("recurrence", None)
            missing = _missing_slots(spec, task["slots"])
            task["missing_slots"] = [s.name for s in missing]
            task["updated_at"] = _iso(now)
            self.store.save(task)
            return TaskTurn(task, self._collecting_reply(task, missing, error=when_error))

        task["status"] = RUNNING
        task["updated_at"] = _iso(now)
        self.store.save(task)
        task = self._advance(task, now)
        return TaskTurn(task, self._reply(task))

    # —— DAG 调度 ——
    def _advance(self, task: dict, now: datetime,
                 confirmed_step: str | None = None) -> dict:
        if task["status"] in (DONE, FAILED, CANCELLED):
            return task
        task["status"] = RUNNING

        while True:
            done_ids = {s["id"] for s in task["steps"] if s["status"] == STEP_DONE}
            pending = [s for s in task["steps"] if s["status"] == STEP_PENDING]
            if not pending:
                break
            ready = [s for s in pending
                     if all(dep in done_ids for dep in s.get("depends_on", []))]
            if not ready:
                task["status"] = FAILED
                task["error"] = "步骤依赖无法满足，任务中止。"
                task["updated_at"] = _iso(now)
                self.store.save(task)
                return task

            step = ready[0]
            if step.get("requires_confirmation") and step["id"] != confirmed_step:
                task["status"] = AWAITING
                task["pending_action"] = self._make_pending(task, step, now)
                task["updated_at"] = _iso(now)
                self.store.save(task)
                return task

            try:
                result = self._run_step(task, step, now)
            except Exception as exc:                      # noqa: BLE001 —— 失败要落盘给用户看
                step["status"] = STEP_FAILED
                step["result"] = str(exc)
                task["status"] = FAILED
                task["error"] = f"步骤「{step['label']}」失败：{exc}"
                task["updated_at"] = _iso(now)
                self.store.save(task)
                return task

            step["status"] = STEP_DONE
            step["result"] = result
            if step["id"] == confirmed_step:
                task["pending_action"] = None
            task["updated_at"] = _iso(now)
            self.store.save(task)

        task["status"] = DONE
        task["result"] = self._final_result(task)
        task["updated_at"] = _iso(now)
        self.store.save(task)
        return task

    def _run_step(self, task: dict, step: dict, now: datetime) -> str:
        kind, sid = task["kind"], step["id"]
        slots = task["slots"]

        if kind == "create_reminder":
            if sid == "normalize_time":
                dt = datetime.fromisoformat(slots["when"])
                if not slots.get("recurrence") and dt <= now:
                    raise ValueError(f"提醒时间 {dt:%Y-%m-%d %H:%M} 已经过去了。")
                return slots.get("when_label") or _format_when(dt, slots.get("recurrence"))
            if sid == "preview":
                when = slots.get("when_label") or slots["when"]
                if slots.get("recurrence"):
                    return f"定时提醒：{when}\n内容：{slots['content']}\n确认后写入提醒列表。"
                return f"将于 {when} 提醒你：{slots['content']}"
            if sid == "commit":
                self.store.insert_reminder(task)
                return "提醒已创建。"

        if kind == "save_preference":
            if sid in ("normalize", "preview"):
                key, value = slots["topic"].strip(), slots["preference"].strip()
                PreferenceStore._clean(key, value)      # 提前校验，别等到用户确认后才失败
                if sid == "preview":
                    return f"长期记忆将更新：{key} → {value}。确认后写入。"
                return f"将记住：{key} → {value}"
            if sid == "commit":
                item = self.memory.upsert(
                    slots["topic"], slots["preference"], source_task=task["task_id"])
                return f"已记住：{item['key']} → {item['value']}"

        if kind == "weekly_digest":
            if sid == "top_songs":
                return _format_song_rows(core.get_most_played(5))
            if sid == "recent_songs":
                return _format_song_rows(core.get_recent_played(5))
            if sid == "recent_chats":
                return _format_chat_rows(core.get_recent_chat_partners(5))
            if sid == "compose":
                results = _step_results(task)
                return (
                    "【本周个人数据周报】\n"
                    f"一、累计听歌 Top 5\n{results.get('top_songs', '')}\n\n"
                    f"二、本周听歌 Top 5\n{results.get('recent_songs', '')}\n\n"
                    f"三、最近聊天对象\n{results.get('recent_chats', '')}"
                )

        raise ValueError(f"未知步骤：{kind}.{sid}")

    def _make_pending(self, task: dict, step: dict, now: datetime) -> dict:
        results = _step_results(task)
        preview = results.get("preview") or step["label"]
        if task["kind"] == "create_reminder":
            tool = "create_reminder"
            params = {
                "content": task["slots"].get("content"),
                "when": task["slots"].get("when"),
                "recurrence": task["slots"].get("recurrence"),
            }
        elif task["kind"] == "save_preference":
            tool = "remember_preference"
            params = {
                "key": task["slots"].get("topic"),
                "value": task["slots"].get("preference"),
            }
        else:
            tool = task["kind"]
            params = {}
        return {
            "action_id": uuid.uuid4().hex,
            "step_id": step["id"],
            "tool": tool,
            "params": params,
            "preview": preview,
            "risk": "write",
            "created_at": _iso(now),
        }

    def _final_result(self, task: dict) -> str:
        results = _step_results(task)
        if task["kind"] == "weekly_digest":
            return results.get("compose") or "周报已生成。"
        if task["kind"] == "create_reminder":
            preview = results.get("preview") or ""
            return f"{results.get('commit', '提醒已创建。')}\n{preview}"
        if task["kind"] == "save_preference":
            return results.get("commit") or "偏好已写入长期记忆。"
        return results.get(task["steps"][-1]["id"]) or "任务完成。"

    def _cancel(self, task: dict, now: datetime) -> dict:
        task["status"] = CANCELLED
        task["pending_action"] = None
        task["result"] = "已取消，未执行任何写操作。"
        task["updated_at"] = _iso(now)
        self.store.save(task)
        return task

    # —— 文案 ——
    def _collecting_reply(self, task: dict, missing: list[SlotSpec],
                          error: str | None = None) -> str:
        spec = TASK_SPECS[task["kind"]]
        lines = [f"【任务 · {spec.title}】还在收集信息。"]
        if error:
            lines.append(f"提示：{error}")
        filled = []
        for s in spec.slots:
            value = task["slots"].get(s.name)
            if not value:
                continue
            if s.name == "when":
                value = task["slots"].get("when_label") or value
            filled.append(f"{s.label}={value}")
        if filled:
            lines.append("已收集：" + "；".join(filled))
        if missing:
            lines.append("还需要：" + "、".join(s.label for s in missing) + "。")
            for s in missing:
                lines.append(f"· {s.question}")
        return "\n".join(lines)

    def _reply(self, task: dict) -> str:
        spec = TASK_SPECS.get(task["kind"])
        title = spec.title if spec else task["kind"]
        if task["status"] == COLLECTING:
            error = task.pop("_last_error", None)
            return self._collecting_reply(task, _missing_slots(spec, task["slots"]),
                                         error=error)
        if task["status"] == AWAITING:
            pending = task.get("pending_action") or {}
            preview = pending.get("preview") or "写操作等待确认。"
            return (
                f"【待确认 · {title}】\n{preview}\n\n"
                "这是写操作，确认后才会执行。回复「确认」执行，或「取消」放弃。"
            )
        if task["status"] == DONE:
            return f"【任务完成 · {title}】\n{task.get('result') or ''}".rstrip()
        if task["status"] == FAILED:
            return f"【任务失败 · {title}】\n{task.get('error') or ''}".rstrip()
        if task["status"] == CANCELLED:
            return f"【任务已取消 · {title}】\n{task.get('result') or ''}".rstrip()
        return f"【任务 · {title}】{task['status']}"


class ConfirmationMismatch(Exception):
    """确认时携带的 action_id 与当前待确认操作不一致（防止确认到旧操作）。"""


# ---------------------------------------------------------------- 文本判定

def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _normalize_decision(text: str) -> str:
    return re.sub(r"[\s。！!，,、；;]", "", text or "")


def _is_cancel(text: str) -> bool:
    t = _normalize_decision(text).lower()
    if t.startswith("/cancel") or t.startswith("cancel"):
        return True
    return t in {"取消", "算了", "不要了", "取消任务", "放弃", "cancel", "/cancel"}


def _confirmation_intent(text: str) -> bool | None:
    t = _normalize_decision(text).lower()
    if t.startswith("确认") or t.startswith("同意") or t.startswith("执行"):
        return True
    if t.startswith("取消") or t.startswith("不要") or t.startswith("拒绝"):
        return False
    if t in {"确认", "确定", "可以", "好的", "好", "同意", "执行", "提交", "是", "是的",
             "嗯", "对", "没问题", "确认执行", "yes", "y", "ok"}:
        return True
    if t in {"取消", "不要", "算了", "不", "否", "拒绝", "不确认", "no", "n"}:
        return False
    return None


def _detect_kind(text: str) -> str | None:
    t = text.strip()
    low = t.lower()
    if low.startswith("/remind"):
        return "create_reminder"
    if low.startswith("/remember"):
        return "save_preference"
    if low in ("/digest", "/weekly", "/周报"):
        return "weekly_digest"
    if re.search(r"(提醒我|提醒一下|设个提醒|叫我一声|叫我)", t):
        return "create_reminder"
    if re.search(r"(记住|记一下|记下|记着|以后都|以后请)", t):
        return "save_preference"
    if re.search(r"(周报|周总结|本周.*(回顾|总结|听歌|聊天)|这周.*(回顾|总结|听歌|聊天)|"
                 r"最近一周.*(听歌|聊天)|总结.*这周)", t):
        return "weekly_digest"
    return None
