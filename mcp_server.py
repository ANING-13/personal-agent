# -*- coding: utf-8 -*-
"""
把个人知识库的能力包装成 MCP Server（Model Context Protocol）。

这样任意支持 MCP 的宿主（Claude Desktop、Cursor、ChatGPT 等）都能直接调用
我的听歌/聊天查询，而不只是 agent.py 自己能用。

运行：python mcp_server.py  （默认 stdio 传输）
工具的真实逻辑在 core.py，这里只做 MCPServer 的 @mcp.tool 包装。
"""
from mcp.server.mcpserver import MCPServer  # mcp 2.x 中 FastMCP 已改名 MCPServer

from core import (
    get_most_played, get_top_singers, get_recent_played,
    get_songs_by_singer, get_song_stats,
    search_songs_semantic, get_chat_with, search_messages_kw,
    get_recent_chat_partners, search_chat_semantic,
)

mcp = MCPServer("personal-agent")


@mcp.tool()
def most_played(limit: int = 5) -> str:
    """查我累计播放最多的歌，以及按歌手聚合的歌手榜（均为 Top N）。
    用在「我最常听什么歌 / 哪个歌手」这类问题。近一周用 recent_played。"""
    return (
        f"【歌曲 Top {limit}】\n{get_most_played(limit)}\n"
        f"【歌手 Top {limit}（合唱按「/」拆分，各计一次）】\n{get_top_singers(limit)}"
    )


@mcp.tool()
def recent_played(limit: int = 5) -> str:
    """查我近一周播放次数最多的歌（Top N）。历史累计用 most_played。"""
    return get_recent_played(limit)


@mcp.tool()
def songs_by_singer(singer: str) -> str:
    """查我听过某个歌手的哪些歌、各放了几次。"""
    return get_songs_by_singer(singer)


@mcp.tool()
def song_stats(name: str) -> str:
    """查某一首歌我放了几次、排第几。"""
    return get_song_stats(name)


@mcp.tool()
def search_songs(question: str) -> str:
    """按语义（风格/情绪）检索我的听歌记录，适合模糊描述（如「有没有很丧/治愈的歌」）。"""
    return search_songs_semantic(question)


@mcp.tool()
def chat_with(partner: str, limit: int = 10) -> str:
    """查我和某个聊天对象最近聊了什么。"""
    return get_chat_with(partner, limit)


@mcp.tool()
def search_messages(keyword: str, limit: int = 10) -> str:
    """按精确关键词搜聊天记录，看谁在什么时候说过含这个词的话。"""
    return search_messages_kw(keyword, limit)


@mcp.tool()
def recent_chats(limit: int = 5) -> str:
    """查最近和哪些聊天对象聊过、各多少条、最后一次是什么时候。"""
    return get_recent_chat_partners(limit)


@mcp.tool()
def search_chat(question: str) -> str:
    """按语义（话题/内容）检索我的聊天记录，适合模糊话题（如「我记得谁提过找工作的事」）。"""
    return search_chat_semantic(question)


if __name__ == "__main__":
    mcp.run()  # 默认 stdio 传输
