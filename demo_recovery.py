# -*- coding: utf-8 -*-
"""验证「失败 → 定位最后健康 checkpoint → 回放重试 → 任务完成」。

剧本：
  1. 注入一个「表不存在」的确定性故障（songs_by_singer 用到的查询），跑一个多步任务 → 中途失败
  2. 从 checkpoint 历史里找到失败前最后一步
  3. 修好故障，从那个 checkpoint 回放 → 任务完成，已成功的步骤不重跑

用法：python -X utf8 demo_recovery.py
"""
import sqlite3
import uuid

import core
import resilience
from agent import get_agent

REAL_QUERY = core._query
QUESTION = "我最常听哪个歌手？再把这个歌手的歌都列出来"
thread_id = f"recovery_{uuid.uuid4().hex[:8]}"
config = {"configurable": {"thread_id": thread_id}}
agent = get_agent()


def broken_query(sql, params=()):
    """模拟 songs 表损坏：只让 songs_by_singer 那条 SQL 失败。"""
    if "artists LIKE" in sql:
        raise sqlite3.OperationalError("no such table: songs")
    return REAL_QUERY(sql, params)


def show_steps(messages):
    for m in messages:
        if m.type == "human":
            print(f"   [用户] {m.content}")
        elif m.type == "ai" and m.tool_calls:
            for tc in m.tool_calls:
                print(f"   [决策] 调 {tc['name']}({tc.get('args', {})})")
        elif m.type == "ai":
            print(f"   [回答] {str(m.content)[:160]}")
        elif m.type == "tool":
            print(f"   [工具返回] {str(m.content)[:120]}")


print("=" * 70)
print("① 注入故障后执行任务")
core._query = broken_query          # 只影响本进程
resilience.clear_cache()
result = agent.invoke({"messages": [("user", QUESTION)]}, config)
show_steps(result["messages"])

print()
print("=" * 70)
print("② checkpoint 历史（最新在前）")
snapshots = list(agent.get_state_history(config))
for i, snap in enumerate(snapshots):
    msgs = snap.values.get("messages", [])
    last = msgs[-1] if msgs else None
    last_desc = ""
    if last is not None:
        if last.type == "tool":
            last_desc = f"工具返回 {str(last.content)[:40]}"
        elif last.type == "ai" and last.tool_calls:
            last_desc = f"决定调 {[t['name'] for t in last.tool_calls]}"
        else:
            last_desc = f"{last.type} 消息"
    print(f"   [{i}] step={snap.metadata.get('step')} next={snap.next} 末条={last_desc}")

print()
print("=" * 70)
print("③ 找失败前最后一步（next 指向 tools 的那个快照）")
target = None
for snap in snapshots:                  # 最新在前，取第一个 next 含 tools 的
    if "tools" in (snap.next or ()):
        target = snap
        break
if target is None:
    print("   没找到可回放点")
    raise SystemExit

cid = target.config["configurable"]["checkpoint_id"]
print(f"   回放点 checkpoint_id = {cid}")
print(f"   该状态已有消息数 = {len(target.values.get('messages', []))}"
      f"（这些不会重跑，直接从下一步继续）")

print()
print("=" * 70)
print("④ 修好故障，从这个 checkpoint 回放")
core._query = REAL_QUERY
resilience.clear_cache()            # 清缓存，确保真的重新执行
replay_cfg = {"configurable": {"thread_id": thread_id, "checkpoint_id": cid}}
resumed = agent.invoke(None, replay_cfg)      # 输入 None = 从该 checkpoint 继续
show_steps(resumed["messages"][len(target.values.get("messages", [])):])
