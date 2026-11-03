# -*- coding: utf-8 -*-
"""
增量同步：拉最新听歌记录，只对「变化」的部分更新，并报告改了啥。

数据同步通用三步：
  1. 采集       fetch/fetch_record.js 拉最新 record.json
  2. 增量识别   按 song_id 做差集 → 新歌 / 播放次数变化 / 掉出总榜
  3. 更新处理   新歌→入库+补描述+加向量库；老歌→覆盖播放次数；掉榜→保留不删

听歌排行是「状态类」数据，所以用覆盖更新（不是日志追加）。
日志类（如聊天流水）才用「增量追加」，那是 ingest_qq 那套 inbox 模式的事。
"""
import json
import sqlite3
import subprocess

from ingest import upsert_record
from enrich import enrich_songs
from build_index import add_songs_to_index
from kb import DB_PATH

FETCH_DIR = "fetch"
RECORD_PATH = "fetch/record.json"


def fetch():
    """采集：跑 Node 脚本拉最新听歌记录。"""
    print("① 采集：拉取最新听歌记录 …")
    subprocess.run(["node", "--env-file=../.env", "fetch_record.js"],
                   cwd=FETCH_DIR, check=True)


def sync():
    fetch()

    with open(RECORD_PATH, encoding="utf-8") as f:
        data = json.load(f)

    conn = sqlite3.connect(DB_PATH)
    print("② 增量识别 + 入库 …")
    new_ids, changed_ids, removed_ids = upsert_record(conn, data)

    print("③ 新歌补描述 …")
    n_enrich = enrich_songs(conn, new_ids) if new_ids else 0

    print("④ 新歌加进向量库 …")
    n_index = add_songs_to_index(new_ids) if new_ids else 0
    conn.close()

    print("\n=== 同步结果 ===")
    print(f"新增 {len(new_ids)} 首（补描述 {n_enrich}，加索引 {n_index}）")
    print(f"播放次数变化 {len(changed_ids)} 首（覆盖更新）")
    print(f"掉出总榜 {len(removed_ids)} 首（保留历史，不删）")
    print("同步完成")


if __name__ == "__main__":
    sync()
