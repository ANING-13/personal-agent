# -*- coding: utf-8 -*-
"""
个人知识库 Agent：结构化 + 语义 混合检索，多数据源（听歌 + 聊天）。

工具（精确查询已拆成窄工具，参数结构化——模型只填值、不写 SQL）：
  · most_played / recent_played / songs_by_singer / song_stats —— 听歌精确查询
  · search_songs  —— 听歌语义检索（"很丧/治愈的歌"）
  · chat_with / search_messages / recent_chats —— 聊天精确查询
  · search_chat  —— 聊天语义检索（"我记得谁提过实习内推"）

核心思路「结构化 + 非结构化混合」：精确字段走 SQL（窄工具），模糊语义走向量。
工具的真实逻辑在 core.py，本文件只做 LangChain 的 @tool 包装（同套逻辑 MCP 侧见 mcp_server.py）。

Agent 是懒加载的：Web 服务启动时不需要 DEEPSEEK_API_KEY，只有真正发起普通对话才构建。
长期记忆通过 MemoryMiddleware 注入系统提示，每轮读取最新偏好。
"""
import os
import sqlite3
import uuid

from langchain.agents import create_agent
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite import SqliteSaver

from core import (
    get_model,
    get_most_played, get_top_singers, get_recent_played,
    get_songs_by_singer, get_song_stats,
    search_songs_semantic, get_chat_with, search_messages_kw,
    get_recent_chat_partners, search_chat_semantic,
)
from memory_store import MemoryMiddleware, get_default_store

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _checkpoint_path() -> str:
    value = os.environ.get("CHECKPOINT_DB_PATH")
    if not value:
        return os.path.join(_BASE_DIR, "checkpoints.sqlite")
    return value if os.path.isabs(value) else os.path.join(_BASE_DIR, value)


@tool
def most_played(limit: int = 5) -> str:
    """查我累计播放次数最多的歌，以及按歌手聚合的歌手榜（均为 Top N）。
    同时返回两个维度，避免只查歌曲榜时低估「三首歌都上榜」的歌手。
    用在「我最常听什么歌」「我最常听哪个歌手/谁」「最喜欢的歌」这类问题。
    近一周的用 recent_played。"""
    return (
        f"【歌曲 Top {limit}】\n{get_most_played(limit)}\n"
        f"【歌手 Top {limit}（合唱按「/」拆分，各计一次）】\n{get_top_singers(limit)}"
    )


@tool
def recent_played(limit: int = 5) -> str:
    """查我近一周播放次数最多的歌（Top N）。用在「最近在听什么」这类带时间词的问题。
    历史累计的用 most_played。"""
    return get_recent_played(limit)


@tool
def songs_by_singer(singer: str) -> str:
    """查我听过某个歌手的哪些歌、各放了几次。用在「我听过 XXX 吗」「XXX 的歌我听得多吗」这类问题。"""
    return get_songs_by_singer(singer)


@tool
def song_stats(name: str) -> str:
    """查某一首歌我放了几次、排第几。用在「某首歌放了几次」「某首歌什么水平」这类问题。"""
    return get_song_stats(name)


@tool
def search_songs(question: str) -> str:
    """按语义（风格/情绪）检索我的听歌记录。适合模糊描述，如"我听过很丧的歌吗"
    "有没有治愈的歌"；不适合精确查询（那用 most_played / songs_by_singer / song_stats）。"""
    return search_songs_semantic(question)


@tool
def chat_with(partner: str, limit: int = 10) -> str:
    """查我和某个聊天对象最近聊了什么。partner 是对方昵称或备注。
    用在「我和张三聊了什么」「我和某人聊过吗」这类问题。"""
    return get_chat_with(partner, limit)


@tool
def search_messages(keyword: str, limit: int = 10) -> str:
    """按精确关键词搜聊天记录，看谁在什么时候说过含这个词的话。
    用在你知道确切用词时，如「谁说过内推」；拿不准用词就用 search_chat 语义检索。"""
    return search_messages_kw(keyword, limit)


@tool
def recent_chats(limit: int = 5) -> str:
    """查最近和哪些聊天对象聊过、各多少条、最后一次是什么时候。
    用在「最近和谁聊天」「这周和谁聊得多」这类按聊天对象聚合的问题。"""
    return get_recent_chat_partners(limit)


@tool
def search_chat(question: str) -> str:
    """按语义（话题/内容）检索我的聊天记录。适合模糊问题，如"我记得谁提过找工作的事"
    "关于考研我们聊过什么"；不适合精确查询（那用 chat_with / search_messages）。"""
    return search_chat_semantic(question)


SYSTEM_PROMPT = (
    "你是我的个人知识库助手。我的数据有两类：\n"
    "【听歌记录】\n"
    "- 精确问题：最常听什么歌/哪个歌手→most_played（同时返回歌曲榜和歌手榜）、"
    "最近在听→recent_played、"
    "听过某歌手吗→songs_by_singer、某首歌放了几次→song_stats\n"
    "- 模糊/风格问题（很丧、治愈、燃、适合什么场景）→ search_songs 语义检索\n"
    "【聊天记录】\n"
    "- 精确问题：我和谁聊了什么→chat_with、按关键词找某句话→search_messages、"
    "最近和谁聊得多→recent_chats\n"
    "- 模糊/话题问题（我记得谁提过某件事、关于某话题聊了什么）→ search_chat 语义检索\n"
    "查不到就说没查到，不要编。\n"
    "· 一次工具调用能拿到答案就立刻回答，不要为了确认反复调用工具。\n"
    "· 回答尽量引用具体记录（歌名/聊天对象/时间）；检索结果不完整或拿不准时明说，不要补全。\n"
    "· 如果系统提示里有【长期记忆】，回答时遵守那些已确认的用户偏好，不要编造未记录的偏好。"
)

_checkpoint_conn = None
_agent = None


def build_agent():
    """构建 Agent（会真正读取模型密钥、打开 checkpoint 库）。"""
    global _checkpoint_conn
    path = _checkpoint_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # 用构造函数传一个长驻连接（from_conn_string 是上下文管理器，退出就关连接，不适合长驻进程）。
    _checkpoint_conn = sqlite3.connect(path, check_same_thread=False)
    checkpointer = SqliteSaver(_checkpoint_conn)
    checkpointer.setup()
    return create_agent(
        get_model(),
        [most_played, recent_played, songs_by_singer, song_stats,
         search_songs, chat_with, search_messages, recent_chats, search_chat],
        checkpointer=checkpointer,
        middleware=[MemoryMiddleware(get_default_store())],
        system_prompt=SYSTEM_PROMPT,
    )


def get_agent():
    """懒加载单例；没有 DEEPSEEK_API_KEY 时只会在第一次普通对话时报错。"""
    global _agent
    if _agent is None:
        _agent = build_agent()
    return _agent


def _run_cli():
    conversions = {}
    current = None
    agent = get_agent()
    while True:
        question = input("你：").strip()
        if question.lower() in ["/exit", "/quit"]:
            break
        elif question.lower() in ["/new", "/reset"]:
            current = str(uuid.uuid4())
            name = input("请输入对话名称：").strip()
            conversions[name] = {'name': name, 'id': current}
            print(f"已创建对话：{name}（ID: {current}）")
        elif question.lower() in ["/list", "/conversions"]:
            if conversions:
                print("当前对话列表：")
                for name, conv in conversions.items():
                    print(f"· {name}（ID: {conv['id']}）")
            else:
                print("没有对话记录")
            continue
        elif question.lower() in ["/switch", "/change"]:
            name = input("请输入要切换的对话名称：").strip()
            if name in conversions:
                current = conversions[name]['id']
                print(f"已切换到对话：{name}(ID: {current})")
            else:
                print("对话不存在")
            continue
        else:
            if current is None:
                print("当前没有对话，请先创建对话")
                continue
            config = {"configurable": {"thread_id": current}}
            result = agent.invoke({"messages": [("user", question)]}, config)
            for m in result["messages"]:
                if m.type == "ai":
                    if m.tool_calls:
                        for tc in m.tool_calls:
                            print(f"[调工具] {tc['name']}({tc['args']})")
                    else:
                        print(f"[回答] {m.content}")
                elif m.type == "tool":
                    print(f"[工具返回] {m.content}")


if __name__ == "__main__":
    _run_cli()
