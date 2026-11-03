# -*- coding: utf-8 -*-
"""
检索质量评测：测量语义检索（search_songs 同款）的 Recall@k 和 MRR。

方法：
  1. 从 eval_set.json 读评测集（query + gold 关键词）
  2. gold = 描述里命中任一关键词的歌（集合，去重）
  3. 对每个 query 跑向量检索，取 top-k
  4. 算 Recall@k（top-k 里捞回了几首 gold）和 MRR（第一首 gold 排第几）

诚实说明：gold 由「描述关键词」定义，与描述同源，测的是「向量检索能否把语义上
该中的歌捞回来」，不是完全独立的人工标注（彻底独立得人工给每首歌打情绪标签）。
"""
import json
import sqlite3
from kb import DB_PATH, load_vectorstore

K = 5


def load_eval_set(path="eval_set.json"):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def gold_ids(conn, keywords):
    cond = " OR ".join("description LIKE ?" for _ in keywords)
    rows = conn.execute(
        f"SELECT song_id FROM songs WHERE description IS NOT NULL AND ({cond})",
        [f"%{k}%" for k in keywords],
    ).fetchall()
    return {r[0] for r in rows}


def recall_at_k(retrieved, gold, k=K):
    if not gold:
        return 0.0
    return len(gold & set(retrieved[:k])) / len(gold)


def mrr(retrieved, gold):
    for i, sid in enumerate(retrieved, start=1):
        if sid in gold:
            return 1.0 / i
    return 0.0


def main():
    conn = sqlite3.connect(DB_PATH)
    vs = load_vectorstore()

    items = load_eval_set()
    print(f"K = {K}\n")
    print(f"{'query':<28}{'gold':>5}{'Recall@5':>10}{'MRR':>8}")
    print("-" * 54)
    recalls, mrrs = [], []
    for it in items:
        gold = gold_ids(conn, it["gold"])
        docs = vs.similarity_search(it["query"], k=K)
        retrieved = [d.metadata["song_id"] for d in docs]
        r = recall_at_k(retrieved, gold)
        m = mrr(retrieved, gold)
        recalls.append(r)
        mrrs.append(m)
        print(f"{it['query']:<28}{len(gold):>5}{r:>10.3f}{m:>8.3f}")

    conn.close()
    print("-" * 54)
    avg_r = sum(recalls) / len(recalls)
    avg_m = sum(mrrs) / len(mrrs)
    print(f"{'平均':<28}{'':>5}{avg_r:>10.3f}{avg_m:>8.3f}")


if __name__ == "__main__":
    main()
