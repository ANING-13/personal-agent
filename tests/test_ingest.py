import sqlite3

import allure

from ingest import upsert_record


def _record():
    return {
        "allData": [
            {"song": {"id": 1, "name": "A", "ar": [{"name": "X"}],
                      "al": {"name": "AL"}}, "playCount": 10},
            {"song": {"id": 2, "name": "B", "ar": [{"name": "Y"}],
                      "al": {"name": "AL"}}, "playCount": 5},
        ],
        "weekData": [
            {"song": {"id": 1, "name": "A", "ar": [{"name": "X"}],
                      "al": {"name": "AL"}}, "playCount": 3},
        ],
    }


@allure.epic("个人数据 Agent")
@allure.feature("数据入库")
@allure.story("歌曲入库")
@allure.title("首次入库字段与排名")
def test_upsert_initial():
    conn = sqlite3.connect(":memory:")
    new_ids, changed_ids, removed_ids = upsert_record(conn, _record())

    assert new_ids == {1, 2}
    assert changed_ids == set()
    assert removed_ids == set()

    row = conn.execute(
        "SELECT name, artists, total_count, total_rank, week_count "
        "FROM songs WHERE song_id=1"
    ).fetchone()
    assert row == ("A", "X", 10, 1, 3)


@allure.epic("个人数据 Agent")
@allure.feature("数据入库")
@allure.story("歌曲入库")
@allure.title("播放次数变化被识别")
def test_upsert_detects_changes():
    conn = sqlite3.connect(":memory:")
    upsert_record(conn, _record())

    data = _record()
    data["allData"][0]["playCount"] = 20
    new_ids, changed_ids, removed_ids = upsert_record(conn, data)

    assert new_ids == set()
    assert changed_ids == {1}
    assert removed_ids == set()
