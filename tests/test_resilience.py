import sqlite3

import resilience


def _no_sleep(_):
    pass


def test_classify_locked_is_retryable():
    exc = sqlite3.OperationalError("database is locked")
    assert resilience.classify_error(exc) == resilience.RETRYABLE


def test_classify_no_such_table_is_permanent():
    exc = sqlite3.OperationalError("no such table: songs")
    assert resilience.classify_error(exc) == resilience.PERMANENT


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
