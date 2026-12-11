import json
import sqlite3

import allure

import resilience


def _no_sleep(_):
    pass


@allure.epic("个人数据 Agent")
@allure.feature("可靠性")
@allure.story("错误分类")
@allure.title("数据库锁归为可重试")
def test_classify_locked_is_retryable():
    exc = sqlite3.OperationalError("database is locked")
    assert resilience.classify_error(exc) == resilience.RETRYABLE


@allure.epic("个人数据 Agent")
@allure.feature("可靠性")
@allure.story("错误分类")
@allure.title("表不存在归为不可重试")
def test_classify_no_such_table_is_permanent():
    exc = sqlite3.OperationalError("no such table: songs")
    assert resilience.classify_error(exc) == resilience.PERMANENT


@allure.epic("个人数据 Agent")
@allure.feature("可靠性")
@allure.story("重试")
@allure.title("失败两次后第三次成功")
def test_retry_then_success(tmp_path, monkeypatch):
    monkeypatch.setattr(resilience, "AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("read timed out")
        return "ok"

    assert resilience.call_with_retry(
        "flaky", flaky, max_attempts=3, sleep=_no_sleep
    ) == "ok"
    assert len(calls) == 3


@allure.epic("个人数据 Agent")
@allure.feature("可靠性")
@allure.story("重试")
@allure.title("确定性错误只执行一次")
def test_permanent_fails_fast(tmp_path, monkeypatch):
    monkeypatch.setattr(resilience, "AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    calls = []

    def broken():
        calls.append(1)
        raise sqlite3.OperationalError("no such table: songs")

    out = resilience.call_with_retry(
        "broken", broken, max_attempts=3, sleep=_no_sleep
    )
    assert len(calls) == 1
    assert "确定性错误" in out


@allure.epic("个人数据 Agent")
@allure.feature("可靠性")
@allure.story("审计日志")
@allure.title("审计日志记录错误类型与尝试次数")
def test_audit_log_records_error(tmp_path, monkeypatch):
    audit = tmp_path / "audit.jsonl"
    monkeypatch.setattr(resilience, "AUDIT_PATH", str(audit))

    def broken():
        raise sqlite3.OperationalError("no such table: songs")

    resilience.call_with_retry("broken", broken, max_attempts=1, sleep=_no_sleep)

    events = [
        json.loads(line)
        for line in audit.read_text(encoding="utf-8").splitlines()
    ]
    assert len(events) == 1
    event = events[0]
    assert event["tool"] == "broken"
    assert event["status"] == "error"
    assert event["error_kind"] == resilience.PERMANENT
    assert event["attempt"] == 1
    assert "no such table" in event["error"]
    assert "duration_ms" in event


@allure.epic("个人数据 Agent")
@allure.feature("可靠性")
@allure.story("缓存")
@allure.title("同参数第二次命中缓存")
def test_cache_hit(tmp_path, monkeypatch):
    monkeypatch.setattr(resilience, "AUDIT_PATH", str(tmp_path / "audit.jsonl"))
    resilience.clear_cache()
    calls = []

    def once():
        calls.append(1)
        return "value"

    assert resilience.call_with_retry("once", once, sleep=_no_sleep) == "value"
    assert resilience.call_with_retry("once", once, sleep=_no_sleep) == "value"
    assert len(calls) == 1
