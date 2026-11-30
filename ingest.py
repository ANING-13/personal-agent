# -*- coding: utf-8 -*-
"""
把网易云听歌记录（record.json）清洗成结构化数据，存进 SQLite。

听歌排行是「结构化数据」，问"我最常听谁"走 SQL 精确查询即可，不需要向量。

增量同步相关：upsert_record() 按 song_id 识别「新歌 / 播放次数变化 / 掉出总榜」，
供 sync.py 复用（sync 只需对新歌补描述+建索引，老歌只覆盖播放次数）。
"""
import json
import sqlite3

from kb import DB_PATH

JSON_PATH = "fetch/record.json"  # 采集器输出（在项目根目录运行）


def _create_table(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS songs (
            song_id     INTEGER PRIMARY KEY,  -- 网易云歌曲 ID（唯一键，同步就靠它）
            name        TEXT,                 -- 歌名
            artists     TEXT,                 -- 歌手，多个用 / 连接
            album       TEXT,                 -- 专辑
            total_count INTEGER,              -- 累计播放次数（来自 allData）
            total_rank  INTEGER,              -- 总排行名次（1=最多）
            week_count  INTEGER,              -- 近一周播放次数（来自 weekData）
            week_rank   INTEGER               -- 近一周名次
        )
    """)


def upsert_record(conn, data):
    """把 record 写进库（覆盖更新），返回 (新歌 id 集合, 播放次数变化的 id 集合, 掉出总榜的 id 集合)。"""
    cur = conn.cursor()
    _create_table(cur)

    # 更新前记住旧数据，用于识别「变化」
    old_count = dict(cur.execute("SELECT song_id, total_count FROM songs").fetchall())
    old_ranked = {sid for sid, rank in cur.execute(
        "SELECT song_id, total_rank FROM songs WHERE total_rank IS NOT NULL").fetchall()}

    new_ranked = set()
    # 总排行（allData）：100 首，playCount 是累计播放次数 → 覆盖更新
    # 用 UPSERT（ON CONFLICT DO UPDATE）而非 INSERT OR REPLACE：后者整行删了重插，
    # 会把 enrich 生成的 description 清空；UPSERT 只更新指定列，description 保留。
    for rank, item in enumerate(data.get("allData", []), start=1):
        s = item["song"]
        cur.execute(
            "INSERT INTO songs (song_id, name, artists, album, total_count, total_rank, week_count, week_rank) "
            "VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(song_id) DO UPDATE SET "
            "name=excluded.name, artists=excluded.artists, album=excluded.album, "
            "total_count=excluded.total_count, total_rank=excluded.total_rank, "
            "week_count=excluded.week_count, week_rank=excluded.week_rank",
            (s["id"], s["name"], "/".join(a["name"] for a in s.get("ar", [])),
             (s.get("al") or {}).get("name", ""), item["playCount"], rank, None, None),
        )
        new_ranked.add(s["id"])

    # 近一周（weekData）：补 week 字段；不在总排行里的歌才新建
    for rank, item in enumerate(data.get("weekData", []), start=1):
        s = item["song"]
        cur.execute(
            "UPDATE songs SET week_count=?, week_rank=? WHERE song_id=?",
            (item["playCount"], rank, s["id"]),
        )
        if cur.rowcount == 0:
            cur.execute(
                "INSERT INTO songs (song_id, name, artists, album, total_count, total_rank, week_count, week_rank) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (s["id"], s["name"], "/".join(a["name"] for a in s.get("ar", [])),
                 (s.get("al") or {}).get("name", ""), None, None,
                 item["playCount"], rank),
            )
    conn.commit()

    # 差集：新歌 / 播放次数变化 / 掉出总榜
    now_count = dict(cur.execute("SELECT song_id, total_count FROM songs").fetchall())
    new_ids = {sid for sid in now_count if sid not in old_count}
    changed_ids = {sid for sid in now_count
                   if sid in old_count and now_count[sid] != old_count[sid]}
    removed_ids = old_ranked - new_ranked   # 之前在榜、现在不在 → 掉出 top100

    return new_ids, changed_ids, removed_ids


def main():
    with open(JSON_PATH, encoding="utf-8") as f:
        data = json.load(f)

    conn = sqlite3.connect(DB_PATH)
    new_ids, changed_ids, removed_ids = upsert_record(conn, data)
    n = conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0]
    print(f"入库完成：共 {n} 首歌")
    print(f"  新增 {len(new_ids)} 首，播放次数变化 {len(changed_ids)} 首，掉出总榜 {len(removed_ids)} 首\n")

    print("播放最多 Top 5：")
    for name, artists, cnt in conn.execute(
        "SELECT name, artists, total_count FROM songs ORDER BY total_count DESC LIMIT 5"):
        print(f"  {name} — {artists}  ({cnt} 次)")

    print("\n近一周 Top 5：")
    for name, artists, cnt in conn.execute(
        "SELECT name, artists, week_count FROM songs "
        "WHERE week_count IS NOT NULL ORDER BY week_count DESC LIMIT 5"):
        print(f"  {name} — {artists}  ({cnt} 次)")
    conn.close()


if __name__ == "__main__":
    main()
