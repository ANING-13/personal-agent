# -*- coding: utf-8 -*-
"""验证持久化 checkpoint：同一个 thread_id 跨进程续聊。

用法（两次用同一个 thread_id、不同问题）：
  python -X utf8 demo_persistence.py <thread_id> "<问题>"

第二次应是全新进程，若 agent 仍记得第一次的上下文，说明状态真的落在磁盘上了。
"""
import sys
from agent import get_agent

thread_id = sys.argv[1]
question = sys.argv[2]
config = {"configurable": {"thread_id": thread_id}}
agent = get_agent()
result = agent.invoke({"messages": [("user", question)]}, config)

print(f"[thread={thread_id}] 问：{question}")
for m in result["messages"]:
    if m.type == "ai" and m.tool_calls:
        for tc in m.tool_calls:
            print(f"    [调工具] {tc['name']}({tc.get('args', {})})")
for m in reversed(result["messages"]):
    if m.type == "ai" and not m.tool_calls:
        print(f"[回答] {m.content}")
        break
