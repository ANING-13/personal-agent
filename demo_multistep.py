# -*- coding: utf-8 -*-
"""验证多步任务：agent 能否连续调用多个工具（工具链）。

跑之前确保 .env 有 DEEPSEEK_API_KEY。用法：python -X utf8 demo_multistep.py
"""
import uuid
from agent import get_agent


def run(q):
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    result = get_agent().invoke({"messages": [("user", q)]}, config)
    print(f"\n{'=' * 60}\n问题：{q}")
    step = 0
    for m in result["messages"]:
        if m.type == "ai" and m.tool_calls:
            for tc in m.tool_calls:
                step += 1
                print(f"  [第 {step} 步] 调工具 {tc['name']}({tc.get('args', {})})")
        elif m.type == "ai" and not m.tool_calls:
            print(f"  [最终回答] {m.content}")


if __name__ == "__main__":
    run("我最常听哪个歌手？这个歌手听得最多的歌是哪首？")
    run("我最近一周在听什么歌？其中累计播放次数最高的是哪首？")
