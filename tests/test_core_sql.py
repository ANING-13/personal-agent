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
