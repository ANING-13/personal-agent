# -*- coding: utf-8 -*-
"""MCP 客户端示例：连 stdio → 列工具 → 调几个工具。演示外部程序如何调用本项目的 MCP Server。"""
import asyncio
import os

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PY = r"D:\projects\personal-agent\mcp_server.py"
PY = r"D:\projects\personal-agent\.venv\Scripts\python.exe"


async def main():
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(
        command=PY,
        args=["-X", "utf8", SERVER_PY],
        env=env,
        cwd=r"D:\projects\personal-agent",
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(f"=== 工具列表（{len(tools.tools)} 个）===")
            for t in tools.tools:
                print("·", t.name, "—", (t.description or "").replace("\n", " ")[:50])

            for name, args in [
                ("most_played", {"limit": 3}),
                ("songs_by_singer", {"singer": "鹿晗"}),
                ("search_songs", {"question": "有没有适合运动时听的歌"}),
            ]:
                print(f"\n=== call {name}({args}) ===")
                r = await session.call_tool(name, args)
                for c in r.content:
                    if getattr(c, "type", "") == "text":
                        print(c.text[:600])


if __name__ == "__main__":
    asyncio.run(main())
