import ast
import sqlite3

import allure

import core
import resilience

_SCHEMA = """
CREATE TABLE songs (
    song_id     INTEGER PRIMARY KEY,
    name        TEXT,
    artists     TEXT,
    album       TEXT,
    total_count INTEGER,
    total_rank  INTEGER,
    week_count  INTEGER,
    week_rank   INTEGER,
    description TEXT
)
"""


def _seed(path):
    conn = sqlite3.connect(path)
    conn.execute(_SCHEMA)
    conn.executemany(
        "INSERT INTO songs VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, "A", "X", "AL", 10, 1, 3, 1, ""),
            (2, "B", "Y", "AL", 5, 2, None, None, ""),
        ],
    )
    conn.commit()
    conn.close()


@allure.epic("个人数据 Agent")
@allure.feature("核心查询")
@allure.story("听歌查询")
@allure.title("累计播放 Top N 排序")
def test_most_played(tmp_path, monkeypatch):
    db = tmp_path / "kb.db"
    _seed(db)
    monkeypatch.setattr(core, "DB_PATH", str(db))
    resilience.clear_cache()

    out = core.get_most_played(5)

    assert "A" in out and "10" in out
    assert out.index("A") < out.index("B")


@allure.epic("个人数据 Agent")
@allure.feature("核心查询")
@allure.story("听歌查询")
@allure.title("按歌手聚合把合唱拆开计入")
def test_top_singers_splits_collaborations(tmp_path, monkeypatch):
    db = tmp_path / "kb.db"
    conn = sqlite3.connect(db)
    conn.execute(_SCHEMA)
    conn.executemany(
        "INSERT INTO songs VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, "A", "X", "AL", 100, 1, None, None, ""),
            (2, "B", "X/黄子韬", "AL", 50, 2, None, None, ""),
            (3, "C", "Y", "AL", 120, 3, None, None, ""),
        ],
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(core, "DB_PATH", str(db))
    resilience.clear_cache()

    rows = ast.literal_eval(core.get_top_singers(5))

    # X = 100 + 合唱 50 = 150，应排第一；
    # 若错误地按整串 artists 分组，X 只有 100，会漏掉合唱并排到 Y（120）后面。
    assert rows[0] == ("X", 150, 2)
    assert ("黄子韬", 50, 1) in rows
    assert ("Y", 120, 1) in rows


@allure.epic("个人数据 Agent")
@allure.feature("核心查询")
@allure.story("听歌查询")
@allure.title("按歌手查歌不误伤他人")
def test_songs_by_singer(tmp_path, monkeypatch):
    db = tmp_path / "kb.db"
    _seed(db)
    monkeypatch.setattr(core, "DB_PATH", str(db))
    resilience.clear_cache()

    out = core.get_songs_by_singer("X")

    assert "A" in out
    assert "B" not in out


@allure.epic("个人数据 Agent")
@allure.feature("核心查询")
@allure.story("聊天查询")
@allure.title("最近聊天对象按时间倒序")
def test_recent_chat_partners(tmp_path, monkeypatch):
    db = tmp_path / "kb.db"
    conn = sqlite3.connect(db)
    conn.execute("""
        CREATE TABLE messages (
            chat_partner TEXT, sender TEXT, content TEXT, msg_time TEXT
        )
    """)
    conn.executemany(
        "INSERT INTO messages VALUES (?,?,?,?)",
        [
            ("小林", "小林", "在吗", "2026-11-20 10:00:00"),
            ("小林", "我", "在", "2026-11-20 10:01:00"),
            ("阿杰", "阿杰", "周五考试", "2026-11-19 09:00:00"),
        ],
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(core, "DB_PATH", str(db))
    resilience.clear_cache()
    out = core.get_recent_chat_partners(5)

    assert "小林" in out
    assert "阿杰" in out
    assert out.index("小林") < out.index("阿杰")   # 按最近消息时间倒序
