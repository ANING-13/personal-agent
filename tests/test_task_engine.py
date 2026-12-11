from datetime import datetime

import allure
import pytest

import task_engine
from memory_store import PreferenceStore
from task_engine import (
    AWAITING, CANCELLED, COLLECTING, DONE, FAILED,
    ConfirmationMismatch, TaskEngine, parse_time,
)

NOW = datetime(2026, 12, 2, 10, 0)   # 周三


@pytest.fixture
def engine(tmp_path):
    memory = PreferenceStore(str(tmp_path / "memory.sqlite"))
    return TaskEngine(str(tmp_path / "tasks.sqlite"), memory=memory,
                      now_fn=lambda: NOW)


# ---------------------------------------------------------------- 时间解析

@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("时间解析")
@allure.title("相对时间与星期解析")
def test_parse_relative_and_weekday_times():
    assert parse_time("明天下午3点", NOW).dt == datetime(2026, 12, 3, 15, 0)
    assert parse_time("周五上午10点半", NOW).dt == datetime(2026, 12, 4, 10, 30)
    assert parse_time("3天后", NOW).dt == datetime(2026, 12, 5, 9, 0)
    assert parse_time("12月5日", NOW).dt == datetime(2026, 12, 5, 9, 0)


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("时间解析")
@allure.title("只给时间时：已过则顺延到明天")
def test_parse_time_only_rolls_to_tomorrow():
    assert parse_time("晚上8点", NOW).dt == datetime(2026, 12, 2, 20, 0)
    late = datetime(2026, 12, 2, 21, 0)
    assert parse_time("晚上8点", late).dt == datetime(2026, 12, 3, 20, 0)


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("时间解析")
@allure.title("每天 / 每晚 / 每周重复规则")
def test_parse_recurring_times():
    daily = parse_time("每天8点", NOW)
    assert daily.recurrence == "daily"
    assert daily.dt == datetime(2026, 12, 3, 8, 0)   # 今天 8 点已过，顺延

    nightly = parse_time("每晚8点", NOW)
    assert nightly.recurrence == "daily"
    assert nightly.dt == datetime(2026, 12, 2, 20, 0)

    weekly = parse_time("每周一上午9点", NOW)
    assert weekly.recurrence == "weekly"
    assert weekly.dt == datetime(2026, 12, 7, 9, 0)


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("时间解析")
@allure.title("“一点小事”不误判为 1 点")
def test_ambiguous_yi_dian_is_not_parsed_as_time():
    # 「一点小事」不是 1:00；没有日期/时段时宁可反问
    assert parse_time("一点小事", NOW) is None


# ---------------------------------------------------------------- 提醒：多轮 + 确认

@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("多轮补槽位 → 确认 → 落库（重复确认幂等）")
@allure.severity(allure.severity_level.CRITICAL)
def test_reminder_multi_turn_needs_confirmation(engine):
    turn = engine.handle_message("t1", "提醒我交实习简历", now=NOW)
    assert turn.task["status"] == COLLECTING
    assert turn.task["slots"]["content"] == "交实习简历"
    assert "什么时候" in turn.reply

    turn = engine.handle_message("t1", "明天下午3点", now=NOW)
    task = turn.task
    assert task["status"] == AWAITING
    assert task["slots"]["content"] == "交实习简历"
    assert task["slots"]["when"] == "2026-12-03T15:00"
    assert task["pending_action"]["tool"] == "create_reminder"
    assert "确认" in turn.reply

    # 确认前绝不能写库
    assert engine.store.list_reminders("t1") == []

    task = engine.confirm(task["task_id"], True, now=NOW)
    assert task["status"] == DONE
    reminders = engine.store.list_reminders("t1")
    assert len(reminders) == 1
    assert reminders[0]["content"] == "交实习简历"

    # 重复确认幂等：不会多出一条提醒
    assert engine.confirm(task["task_id"], True, now=NOW)["status"] == DONE
    assert len(engine.store.list_reminders("t1")) == 1


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("拒绝确认不写提醒")
def test_reminder_cancel_does_not_write(engine):
    engine.handle_message("t2", "提醒我明天下午3点交简历", now=NOW)
    task = engine.store.active_for_thread("t2")
    assert task["status"] == AWAITING

    task = engine.confirm(task["task_id"], False, now=NOW)
    assert task["status"] == CANCELLED
    assert engine.store.list_reminders("t2") == []


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("取消命令结束任务")
def test_cancel_command(engine):
    engine.handle_message("t3", "提醒我交简历", now=NOW)
    turn = engine.handle_message("t3", "取消", now=NOW)
    assert turn.task["status"] == CANCELLED
    assert engine.store.active_for_thread("t3") is None


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("过去时间被拒绝并重新收集")
def test_past_time_is_rejected(engine):
    turn = engine.handle_message("t4", "提醒我今天9点开会", now=NOW)
    assert turn.task["status"] == COLLECTING
    assert "已经过去" in turn.reply
    assert "when" in turn.task["missing_slots"]


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("action_id 不匹配抛 ConfirmationMismatch")
@allure.severity(allure.severity_level.CRITICAL)
def test_confirmation_action_id_mismatch(engine):
    engine.handle_message("t5", "提醒我明天下午3点交简历", now=NOW)
    task = engine.store.active_for_thread("t5")
    with pytest.raises(ConfirmationMismatch):
        engine.confirm(task["task_id"], True, action_id="wrong", now=NOW)
    assert engine.store.list_reminders("t5") == []


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("每天 8 点的重复提醒落库")
def test_recurring_reminder(engine):
    turn = engine.handle_message("t6", "每天8点提醒我喝水", now=NOW)
    assert turn.task["status"] == AWAITING
    assert turn.task["slots"]["recurrence"] == "daily"
    assert "定时提醒" in turn.reply

    task = engine.confirm(turn.task["task_id"], True, now=NOW)
    assert task["status"] == DONE
    reminder = engine.store.list_reminders("t6")[0]
    assert reminder["recurrence"] == "daily"
    assert reminder["content"] == "喝水"


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("同一 task_id 重复写入只保留一条提醒")
def test_insert_reminder_is_idempotent_by_task_id(engine):
    task = {
        "task_id": "fixed-task",
        "thread_id": "dup",
        "slots": {
            "content": "喝水",
            "when": "2026-12-03T15:00",
            "recurrence": None,
        },
    }

    engine.store.insert_reminder(task)
    engine.store.insert_reminder(task)

    assert len(engine.store.list_reminders("dup")) == 1


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("提醒任务")
@allure.title("/remind 与 /cancel 命令")
def test_slash_commands(engine):
    turn = engine.handle_message("cmd", "/remind 明天下午3点交简历", now=NOW)
    assert turn.task["status"] == AWAITING

    turn = engine.handle_message("cmd", "/cancel task", now=NOW)
    assert turn.task["status"] == CANCELLED
    assert engine.store.list_reminders("cmd") == []


# ---------------------------------------------------------------- 偏好：多轮 + 长期记忆

@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("偏好任务")
@allure.title("多轮补偏好 → 确认后写长期记忆")
@allure.severity(allure.severity_level.CRITICAL)
def test_preference_multi_turn_writes_memory_after_confirm(engine):
    turn = engine.handle_message("p1", "记住", now=NOW)
    assert turn.task["status"] == COLLECTING
    assert set(turn.task["missing_slots"]) == {"topic", "preference"}

    turn = engine.handle_message("p1", "音乐偏好", now=NOW)
    assert turn.task["slots"]["topic"] == "音乐偏好"
    assert turn.task["missing_slots"] == ["preference"]

    turn = engine.handle_message("p1", "睡前听安静的歌", now=NOW)
    assert turn.task["status"] == AWAITING
    assert engine.memory.list() == []          # 确认前不写

    task = engine.confirm(turn.task["task_id"], True, now=NOW)
    assert task["status"] == DONE
    items = engine.memory.list()
    assert len(items) == 1
    assert items[0]["key"] == "音乐偏好"
    assert items[0]["value"] == "睡前听安静的歌"


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("偏好任务")
@allure.title("一句话抽取偏好槽位")
def test_preference_can_be_extracted_in_one_message(engine):
    turn = engine.handle_message("p2", "记住我喜欢民谣", now=NOW)
    assert turn.task["status"] == AWAITING
    assert turn.task["slots"]["topic"] == "喜好"
    assert turn.task["slots"]["preference"] == "喜欢民谣"


# ---------------------------------------------------------------- DAG

def _sample_core(monkeypatch, calls):
    def top(limit=5):
        calls.append("top_songs")
        return "[('A', 'X', 10), ('B', 'Y', 5)]"

    def recent(limit=5):
        calls.append("recent_songs")
        return "[('B', 'Y', 3)]"

    def chats(limit=5):
        calls.append("recent_chats")
        return "[('小林', 2, '2026-12-01 10:00:00')]"

    monkeypatch.setattr(task_engine.core, "get_most_played", top)
    monkeypatch.setattr(task_engine.core, "get_recent_played", recent)
    monkeypatch.setattr(task_engine.core, "get_recent_chat_partners", chats)


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("周报 DAG")
@allure.title("周报按 DAG 顺序执行并汇总")
def test_weekly_digest_runs_dag(engine, monkeypatch):
    calls = []
    _sample_core(monkeypatch, calls)

    turn = engine.handle_message("d1", "帮我做这周的周报", now=NOW)
    task = turn.task
    assert task["status"] == DONE
    assert calls == ["top_songs", "recent_songs", "recent_chats"]
    assert all(s["status"] == "done" for s in task["steps"])
    compose = next(s for s in task["steps"] if s["id"] == "compose")
    assert compose["result"] is not None
    assert "周报" in turn.reply
    assert "A" in turn.reply and "小林" in turn.reply


@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("周报 DAG")
@allure.title("周报某步失败 → 任务 failed")
def test_weekly_digest_failure_stops_task(engine, monkeypatch):
    def broken(limit=5):
        raise TimeoutError("read timed out")

    monkeypatch.setattr(task_engine.core, "get_most_played", broken)

    turn = engine.handle_message("d2", "周报", now=NOW)
    assert turn.task["status"] == FAILED
    assert "失败" in turn.reply
    assert "top_songs" in turn.task["error"] or "查询累计" in turn.task["error"]


# ---------------------------------------------------------------- 持久化

@allure.epic("个人数据 Agent")
@allure.feature("任务引擎")
@allure.story("状态持久化")
@allure.title("重启引擎后任务状态仍在")
def test_task_state_survives_engine_restart(tmp_path):
    db = str(tmp_path / "tasks.sqlite")
    mem = PreferenceStore(str(tmp_path / "memory.sqlite"))
    first = TaskEngine(db, memory=mem, now_fn=lambda: NOW)
    first.handle_message("persist", "提醒我交简历", now=NOW)

    second = TaskEngine(db, memory=mem, now_fn=lambda: NOW)
    active = second.store.active_for_thread("persist")
    assert active is not None
    assert active["slots"]["content"] == "交简历"

    turn = second.handle_message("persist", "明天下午3点", now=NOW)
    assert turn.task["status"] == AWAITING
