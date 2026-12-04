# -*- coding: utf-8 -*-
"""长期记忆：用户明确确认过的偏好，存 SQLite，并在每次模型调用前注入系统提示。

为什么要单独一层：
  · checkpoint 记的是「这次对话说过什么」，会话结束/换 thread 就看不到了；
  · 长期记忆记的是「用户是谁、喜欢什么」，跨 thread、跨进程都应该在。
  · 写入必须经过用户确认（见 task_engine.save_preference），不能由模型悄悄改。

数据模型刻意保持简单：一个 key 一条 value。冲突时后写覆盖先写（updated_at 可见），
不做多值合并、置信度衰减——这些是生产系统才需要的能力，demo 里写清楚边界即可。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_path(env_name: str, default_name: str) -> str:
    """环境变量可覆盖存储路径；相对路径按项目根目录解析（与 kb.py 一致）。"""
    value = os.environ.get(env_name)
    if not value:
        return os.path.join(_BASE_DIR, default_name)
    return value if os.path.isabs(value) else os.path.join(_BASE_DIR, value)


MEMORY_DB_PATH = _resolve_path("MEMORY_DB_PATH", "memory.sqlite")

MAX_KEY_LEN = 40
MAX_VALUE_LEN = 500


class PreferenceStore:
    """用户偏好的读写。每次操作独立连接，避免 FastAPI 多线程共享同一连接。"""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or MEMORY_DB_PATH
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
                    CREATE TABLE IF NOT EXISTS preferences (
                        key         TEXT PRIMARY KEY,
                        value       TEXT NOT NULL,
                        source_task TEXT,
                        created_at  TEXT NOT NULL,
                        updated_at  TEXT NOT NULL
                    )
                """)
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _clean(key: str, value: str) -> tuple[str, str]:
        key = (key or "").strip()
        value = (value or "").strip()
        if not key:
            raise ValueError("偏好类别不能为空")
        if not value:
            raise ValueError("偏好内容不能为空")
        if len(key) > MAX_KEY_LEN:
            raise ValueError(f"偏好类别太长（最多 {MAX_KEY_LEN} 字）")
        if len(value) > MAX_VALUE_LEN:
            raise ValueError(f"偏好内容太长（最多 {MAX_VALUE_LEN} 字）")
        return key, value

    def upsert(self, key: str, value: str, source_task: str | None = None) -> dict:
        key, value = self._clean(key, value)
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("""
                    INSERT INTO preferences (key, value, source_task, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value=excluded.value,
                        source_task=excluded.source_task,
                        updated_at=excluded.updated_at
                """, (key, value, source_task, now, now))
                conn.commit()
            finally:
                conn.close()
        return self.get(key) or {}

    def get(self, key: str) -> dict | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT key, value, source_task, created_at, updated_at "
                    "FROM preferences WHERE key=?", (key,),
                ).fetchone()
            finally:
                conn.close()
        return dict(row) if row else None

    def list(self) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT key, value, source_task, created_at, updated_at "
                    "FROM preferences ORDER BY updated_at DESC, key"
                ).fetchall()
            finally:
                conn.close()
        return [dict(r) for r in rows]

    def delete(self, key: str) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM preferences WHERE key=?", (key,))
                conn.commit()
            finally:
                conn.close()
        return bool(cur.rowcount)

    def render_prompt(self, max_items: int = 20) -> str:
        """渲染成一段可拼进 system prompt 的文本；没有偏好时返回空串。"""
        items = self.list()[:max_items]
        if not items:
            return ""
        lines = ["【长期记忆 · 用户偏好（均由用户确认过）】"]
        for item in items:
            lines.append(f"- {item['key']}：{item['value']}")
        lines.append("回答时遵守这些偏好；没有记录的偏好不要编造。")
        return "\n".join(lines)


_default_store: PreferenceStore | None = None
_default_lock = threading.Lock()


def get_default_store() -> PreferenceStore:
    """进程内共享一个 store，方便 Agent 和任务引擎读到同一份记忆。"""
    global _default_store
    if _default_store is None:
        with _default_lock:
            if _default_store is None:
                _default_store = PreferenceStore()
    return _default_store


def reset_default_store():
    """测试用：丢弃单例，下一次 get_default_store() 重新读取环境变量。"""
    global _default_store
    with _default_lock:
        _default_store = None


class MemoryMiddleware(AgentMiddleware):
    """每次模型调用前，把最新长期记忆追加到 system message。

    用中间件而不是把偏好塞进用户消息：
      · 不污染对话历史，也不会被 checkpoint 反复累加；
      · 记忆更新后，下一轮模型调用立即生效。
    """

    name = "user_preference_memory"

    def __init__(self, store: PreferenceStore | None = None):
        super().__init__()
        self.store = store or get_default_store()

    @staticmethod
    def _inject(request, memory: str):
        base = request.system_message
        if base is None:
            content = memory
        else:
            base_content = base.content
            if isinstance(base_content, str):
                content = f"{base_content}\n\n{memory}"
            else:  # 多模态 system content（本项目不用，但别让它崩）
                content = [*base_content, {"type": "text", "text": memory}]
        return request.override(system_message=SystemMessage(content=content))

    def wrap_model_call(self, request, handler):
        memory = self.store.render_prompt()
        return handler(self._inject(request, memory) if memory else request)

    async def awrap_model_call(self, request, handler):
        memory = self.store.render_prompt()
        return await handler(self._inject(request, memory) if memory else request)
