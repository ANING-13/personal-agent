# -*- coding: utf-8 -*-
"""
给每首歌生成「风格/情绪描述」，供语义检索用。

网易云给的只有歌名+歌手，撑不起"很丧/治愈"这类语义查询。
这里用 LLM 批量给每首歌补一段描述（流派/情绪/场景），写回 SQLite 的 description 列。

局限：LLM 对冷门歌的了解有限，描述是「推断」不是「事实」；后续可用歌词替换增强。

增量同步相关：enrich_songs() 只处理 description 为空的歌（即新入库的歌），
供 sync.py 复用 —— 老歌的描述不用重复生成。
"""
import json
import os
import sqlite3
from dotenv import load_dotenv
from openai import OpenAI

from kb import DB_PATH

load_dotenv()  # 加载本项目根目录的 .env
client = OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com")
BATCH = 20


def gen_batch(items):
    """items: [(song_id, name, artists)] → {song_id: description}"""
    lines = "\n".join(f"{sid}|{name}|{artists}" for sid, name, artists in items)
    prompt = (
        f"你是音乐风格分析助手。下面有 {len(items)} 首歌（每行格式：id|歌名|歌手）。\n"
        "请为每首歌生成一句「风格/情绪描述」（40-80 字），涵盖：音乐流派、情绪基调、适合场景。\n"
        "如果不确定某首歌，就根据歌手和歌名的字面做合理推断。\n"
        "只输出 JSON，不要输出其他任何文字。格式：\n"
        '{"songs": [{"id": <整数>, "description": "<描述>"}]}\n\n'
        f"歌曲列表：\n{lines}"
    )
    resp = client.chat.completions.create(
        model="deepseek-chat",
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
        temperature=0.3,
    )
    data = json.loads(resp.choices[0].message.content)
    return {s["id"]: s["description"] for s in data.get("songs", [])}


def enrich_songs(conn, song_ids=None):
    """给没描述的歌生成描述。song_ids=None 处理全部缺失；否则只处理这几首。返回处理了几首。"""
    if song_ids is not None and not song_ids:
        return 0
    cur = conn.cursor()
    try:
        cur.execute("ALTER TABLE songs ADD COLUMN description TEXT")
    except sqlite3.OperationalError:
        pass  # 列已存在

    sql = "SELECT song_id, name, artists FROM songs WHERE description IS NULL"
    params = ()
    if song_ids is not None:
        sql += " AND song_id IN (%s)" % ",".join("?" * len(song_ids))
        params = tuple(song_ids)
    rows = cur.execute(sql, params).fetchall()

    done = 0
    for i in range(0, len(rows), BATCH):
        batch = rows[i:i + BATCH]
        desc_map = gen_batch(batch)
        for sid, name, artists in batch:
            desc = desc_map.get(sid)
            if desc:
                cur.execute("UPDATE songs SET description=? WHERE song_id=?", (desc, sid))
                done += 1
            else:
                print(f"  ⚠️ 没拿到描述：{name} (id={sid})")
        conn.commit()
    return done


def main():
    conn = sqlite3.connect(DB_PATH)
    done = enrich_songs(conn)
    print(f"完成：{done} 首已生成描述")
    conn.close()


if __name__ == "__main__":
    main()
