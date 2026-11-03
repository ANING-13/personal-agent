# -*- coding: utf-8 -*-
"""
把每首歌的「风格/情绪描述」向量化，存进 FAISS 向量库。

语义检索（"我听过很丧的歌吗"）就靠这个：问题向量化后，在描述向量里找最接近的。
和 SQLite 的关系：FAISS 只存描述向量 + song_id，精确字段（播放次数/排名）仍在 SQLite。

增量同步相关：add_songs_to_index() 只把「新歌」加进已有索引（不用全量重建），
main() 是全量重建（首次或数据大改时用）。
"""
import os
import sqlite3
from langchain_community.vectorstores import FAISS
from langchain_community.vectorstores.utils import DistanceStrategy

from kb import SiliconFlowEmbeddings, DB_PATH, INDEX_PATH


def _fetch_rows(conn, song_ids=None):
    sql = "SELECT song_id, name, artists, description FROM songs WHERE description IS NOT NULL"
    params = ()
    if song_ids is not None:
        sql += " AND song_id IN (%s)" % ",".join("?" * len(song_ids))
        params = tuple(song_ids)
    return conn.execute(sql, params).fetchall()


def _texts_metas(rows):
    texts = [f"{name}（{artists}）：{desc}" for sid, name, artists, desc in rows]
    metas = [{"song_id": sid, "name": name, "artists": artists}
             for sid, name, artists, desc in rows]
    return texts, metas


def add_songs_to_index(song_ids):
    """增量：把指定的歌加进已有向量库（新歌入库后调用，不用重建整个索引）。返回加了几首。"""
    if not song_ids:
        return 0
    conn = sqlite3.connect(DB_PATH)
    rows = _fetch_rows(conn, list(song_ids))
    conn.close()
    if not rows:
        return 0
    texts, metas = _texts_metas(rows)
    emb = SiliconFlowEmbeddings(api_key=os.environ["SILICONFLOW_API_KEY"])
    vs = FAISS.load_local(INDEX_PATH, emb, allow_dangerous_deserialization=True)
    vs.add_texts(texts, metadatas=metas)
    vs.save_local(INDEX_PATH)
    return len(rows)


def main():
    """全量重建索引。"""
    conn = sqlite3.connect(DB_PATH)
    rows = _fetch_rows(conn)
    conn.close()
    texts, metas = _texts_metas(rows)
    emb = SiliconFlowEmbeddings(api_key=os.environ["SILICONFLOW_API_KEY"])
    vs = FAISS.from_texts(texts, emb, metadatas=metas,
                          distance_strategy=DistanceStrategy.COSINE)
    vs.save_local(INDEX_PATH)
    print(f"✅ 向量库构建完成：{len(texts)} 首歌 → {INDEX_PATH}/")


if __name__ == "__main__":
    main()
