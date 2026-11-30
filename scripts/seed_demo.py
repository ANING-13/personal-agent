# -*- coding: utf-8 -*-
"""生成一份可运行的示例数据（不包含任何真实个人信息）。

用法：
    python scripts/seed_demo.py
    python scripts/seed_demo.py --db demo.db
    python scripts/seed_demo.py --db /tmp/demo.db

生成：
    - songs 表：12 首虚构歌曲，含 description（可直接 build_index）
    - messages 表：16 条虚构聊天，含 msg_uid 幂等去重

重复运行不会产生重复消息；歌曲按 song_id 覆盖更新。
"""
import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from message_store import MessageWriter, ensure_schema  # noqa: E402

# song_id, name, artists, album, total_count, total_rank, week_count, week_rank, description
_SONGS = [
    (900001, "夜航", "林屿", "示例专辑", 128, 1, 21, 1,
     "民谣，安静温柔，带一点忧郁，适合深夜和雨天"),
    (900002, "晴天信号", "周野", "示例专辑", 116, 2, 18, 2,
     "流行，明亮治愈，适合通勤和清晨"),
    (900003, "逆风", "赤潮乐队", "示例专辑", 104, 3, 15, 3,
     "摇滚，热血有力量，适合运动和健身"),
    (900004, "雨巷", "苏禾", "示例专辑", 98, 4, 9, 5,
     "民谣，安静怀旧，适合雨天独处"),
    (900005, "霓虹", "陈默", "示例专辑", 91, 5, 17, 4,
     "电子，动感节奏强，适合夜跑"),
    (900006, "旧信", "林屿", "示例专辑", 87, 6, 6, 7,
     "民谣，怀旧伤感，适合离别和回忆"),
    (900007, "星河", "周野", "示例专辑", 82, 7, 12, 6,
     "流行，温暖治愈，适合睡前放松"),
    (900008, "燃烧的边界", "赤潮乐队", "示例专辑", 76, 8, 8, 8,
     "摇滚，燃，节奏感强，适合健身"),
    (900009, "慢海", "苏禾", "示例专辑", 70, 9, 5, 10,
     "独立，松弛慵懒，适合海边散步"),
    (900010, "午夜列车", "陈默", "示例专辑", 65, 10, 7, 9,
     "电子，孤独忧郁，适合深夜"),
    (900011, "晨光", "周野", "示例专辑", 60, 11, 4, 11,
     "流行，明亮轻快，适合清晨"),
    (900012, "归途", "林屿", "示例专辑", 55, 12, 3, 12,
     "民谣，思乡温柔，适合旅途"),
]

# source, partner, sender, sender_id, content, msg_time
_MESSAGES = [
    ("seed_demo", "小林", "小林", "10001", "明天下午一起对一下实习内推的材料？", "2026-11-20 10:00:00"),
    ("seed_demo", "小林", "我", "self", "好，我把简历发你", "2026-11-20 10:02:00"),
    ("seed_demo", "小林", "小林", "10001", "你上次说的那个 agent 项目进展怎么样？", "2026-11-20 10:05:00"),
    ("seed_demo", "小林", "我", "self", "在补多轮任务状态和写操作确认", "2026-11-20 10:07:00"),
    ("seed_demo", "阿杰", "阿杰", "10002", "考研报名截止是不是这周五？", "2026-11-21 09:30:00"),
    ("seed_demo", "阿杰", "我", "self", "对，别忘了确认信息", "2026-11-21 09:32:00"),
    ("seed_demo", "阿杰", "阿杰", "10002", "推荐一下最近看的电影", "2026-11-22 20:10:00"),
    ("seed_demo", "阿杰", "我", "self", "最近在看一部叫《夜航》的片子", "2026-11-22 20:15:00"),
    ("seed_demo", "项目群", "小林", "10001", "寒招宣讲的物资谁去领？", "2026-11-23 14:00:00"),
    ("seed_demo", "项目群", "阿杰", "10002", "我去吧，下午有空", "2026-11-23 14:03:00"),
    ("seed_demo", "项目群", "我", "self", "那我负责认证表", "2026-11-23 14:05:00"),
    ("seed_demo", "项目群", "小林", "10001", "周五晚上聚餐，统计一下人数", "2026-11-24 18:00:00"),
    ("seed_demo", "项目群", "我", "self", "我参加", "2026-11-24 18:02:00"),
    ("seed_demo", "考研群", "阿杰", "10002", "有没有人一起自习？", "2026-11-25 08:00:00"),
    ("seed_demo", "考研群", "我", "self", "图书馆四楼", "2026-11-25 08:03:00"),
    ("seed_demo", "小林", "小林", "10001", "周末去爬梧桐山吗？", "2026-11-25 21:00:00"),
]


def _ensure_songs(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS songs (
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
    """)
    conn.executemany("""
        INSERT INTO songs (song_id, name, artists, album, total_count, total_rank,
                           week_count, week_rank, description)
        VALUES (?,?,?,?,?,?,?,?,?)
        ON CONFLICT(song_id) DO UPDATE SET
            name=excluded.name, artists=excluded.artists, album=excluded.album,
            total_count=excluded.total_count, total_rank=excluded.total_rank,
            week_count=excluded.week_count, week_rank=excluded.week_rank,
            description=excluded.description
    """, _SONGS)


def main():
    parser = argparse.ArgumentParser(description="生成示例数据（虚构内容，不含真实个人信息）")
    parser.add_argument("--db", default="demo.db", help="SQLite 路径，默认 demo.db")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    try:
        _ensure_songs(conn)
        ensure_schema(conn)
        writer = MessageWriter(conn)
        for msg in _MESSAGES:
            writer.add(*msg)
        conn.commit()
        n_songs = conn.execute(
            "SELECT COUNT(*) FROM songs WHERE song_id BETWEEN 900001 AND 900999"
        ).fetchone()[0]
        n_msgs = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE source='seed_demo'"
        ).fetchone()[0]
    finally:
        conn.close()

    print(f"示例数据已写入：{db_path}")
    print(f"   歌曲 {n_songs} 首，消息 {n_msgs} 条"
          f"（本次新增 {writer.inserted} 条，跳过重复 {writer.skipped} 条）")
    print("\n下一步：")
    print(f"   KB_DB_PATH={db_path} python agent.py")
    print("   语义检索需先建索引（需要 SILICONFLOW_API_KEY）：")
    print(f"   KB_DB_PATH={db_path} KB_SONG_INDEX_PATH=demo_song_index python build_index.py")
    print(f"   KB_DB_PATH={db_path} KB_CHAT_INDEX_PATH=demo_chat_index python build_chat_index.py")


if __name__ == "__main__":
    main()
