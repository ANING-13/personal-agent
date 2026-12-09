import sqlite3

import allure

from message_store import MessageWriter, ensure_schema, make_uid


def _conn():
    conn = sqlite3.connect(":memory:")
    ensure_schema(conn)
    return conn


@allure.epic("个人数据 Agent")
@allure.feature("聊天入库")
@allure.story("幂等去重")
@allure.title("消息 uid 稳定")
def test_make_uid_is_stable():
    assert make_uid("p", "s", "1", "t", "c", 1) == make_uid("p", "s", "1", "t", "c", 1)
    assert make_uid("p", "s", "1", "t", "c", 1) != make_uid("p", "s", "1", "t", "c", 2)


@allure.epic("个人数据 Agent")
@allure.feature("聊天入库")
@allure.story("幂等去重")
@allure.title("同批相同消息算两条")
def test_same_batch_occurrences_are_distinct():
    conn = _conn()
    writer = MessageWriter(conn)
    assert writer.add("src", "p", "s", "1", "hello", "2026-01-01") is True
    assert writer.add("src", "p", "s", "1", "hello", "2026-01-01") is True
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2


@allure.epic("个人数据 Agent")
@allure.feature("聊天入库")
@allure.story("幂等去重")
@allure.title("重复导入不新增")
def test_reimport_is_idempotent():
    conn = _conn()
    first = MessageWriter(conn)
    first.add("src", "p", "s", "1", "hello", "2026-01-01")
    first.add("src", "p", "s", "1", "hello", "2026-01-01")

    second = MessageWriter(conn)
    assert second.add("src", "p", "s", "1", "hello", "2026-01-01") is False
    assert second.add("src", "p", "s", "1", "hello", "2026-01-01") is False
    assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
