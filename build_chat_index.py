# -*- coding: utf-8 -*-
"""
把聊天消息向量化，存进 FAISS 向量库（chat_index/）。

语义检索（"我记得谁提过实习内推"）就靠这个：问题向量化后，在消息向量里找最接近的。
和 SQLite 的关系：FAISS 只存「消息文本 + 元数据」，精确字段（对象/时间）仍在 SQLite 的 messages 表。

先跑 ingest_qq_nt.py 把真实聊天记录灌进 kb.db，再跑本脚本建向量库。
"""
import os
import sqlite3
from langchain_community.vectorstores import FAISS
from langchain_community.vectorstores.utils import DistanceStrategy

from kb import SiliconFlowEmbeddings, DB_PATH, CHAT_INDEX_PATH

MAX_TEXT_LEN = 400   # 嵌入文本最大长度（bge-large-zh 上限约 512 token，留余量）


def _clean(text):
    """去掉会让 embedding API 报错的特殊字符（除 \\n \\t 外的控制符）。"""
    return "".join(c for c in text if c in "\n\t" or ord(c) >= 32)


def main():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT msg_id, sender, chat_partner, content, msg_time FROM messages "
        "ORDER BY msg_id").fetchall()
    conn.close()

    # 嵌入的文本带上「谁在哪个会话说了什么」，这样"谁提过X"这类问题也能命中
    # 清洗控制字符 + 截断超长（原始 content 仍完整存 SQLite，这里只处理索引文本）
    texts = [f"{sender} @ {chat_partner}：{_clean(content)}"[:MAX_TEXT_LEN]
             for _, sender, chat_partner, content, _ in rows]
    metas = [{"msg_id": mid, "sender": sender, "chat_partner": partner, "msg_time": t}
             for mid, sender, partner, _, t in rows]

    emb = SiliconFlowEmbeddings(api_key=os.environ["SILICONFLOW_API_KEY"])
    vs = FAISS.from_texts(texts, emb, metadatas=metas,
                          distance_strategy=DistanceStrategy.COSINE)
    vs.save_local(CHAT_INDEX_PATH)
    print(f"✅ 聊天向量库构建完成：{len(texts)} 条消息 → {CHAT_INDEX_PATH}/")


if __name__ == "__main__":
    main()
