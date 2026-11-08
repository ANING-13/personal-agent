# -*- coding: utf-8 -*-
"""
个人知识库 Agent：结构化 + 语义 混合检索，多数据源（听歌 + 聊天）。

工具（精确查询已拆成窄工具，参数结构化——模型只填值、不写 SQL）：
  · most_played / recent_played / songs_by_singer / song_stats —— 听歌精确查询
  · search_songs  —— 听歌语义检索（"很丧/治愈的歌"）
  · chat_with / search_messages —— 聊天精确查询
  · search_chat  —— 聊天语义检索（"我记得谁提过实习内推"）

核心思路「结构化 + 非结构化混合」：精确字段走 SQL（窄工具），模糊语义走向量。
"""
import uuid
import sqlite3
from langchain_deepseek import ChatDeepSeek
from langchain_core.tools import tool
from langchain.agents import create_agent
from langgraph.checkpoint.memory import MemorySaver

from kb import DB_PATH, CHAT_INDEX_PATH, load_vectorstore   # 共享的 Embedding 封装 + 向量库加载（kb.py）

# 加载向量库（build_index.py / build_chat_index.py 生成的；Embedding 封装在 kb.py）
vectorstore = load_vectorstore()                        # 听歌向量库（song_index）
chat_vectorstore = load_vectorstore(CHAT_INDEX_PATH)    # 聊天向量库（chat_index）


def _run_sql(sql: str, params: tuple = ()) -> str:
    """执行参数化 SQL（? 占位符），返回结果字符串。所有精确工具共用。"""
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return str(rows) if rows else "没查到结果"
    except Exception as e:
        return f"查询出错：{e}"


model = ChatDeepSeek(model="deepseek-chat")


def _expand_query(question: str) -> str:
    """把场景化问题改写成关键词密集的检索查询（补近义词/场景词），提高向量召回。"""
    try:
        resp = model.invoke(
            "把下面这句话改写成用于向量检索的简短查询：保留原意、补充近义词和场景关键词，"
            "只输出改写后的查询，不要解释。\n原句：" + question
        )
        return (resp.content or question).strip() or question
    except Exception:
        return question


@tool
def most_played(limit: int = 5) -> str:
    """查我累计播放次数最多的歌（Top N）。用在「我最常听什么/谁」「最喜欢的歌」这类问题。
    近一周的用 recent_played。"""
    return _run_sql(
        "SELECT name, artists, total_count FROM songs ORDER BY total_count DESC LIMIT ?",
        (limit,),
    )


@tool
def recent_played(limit: int = 5) -> str:
    """查我近一周播放次数最多的歌（Top N）。用在「最近在听什么」这类带时间词的问题。
    历史累计的用 most_played。"""
    return _run_sql(
        "SELECT name, artists, week_count FROM songs "
        "WHERE week_count IS NOT NULL ORDER BY week_count DESC LIMIT ?",
        (limit,),
    )


@tool
def songs_by_singer(singer: str) -> str:
    """查我听过某个歌手的哪些歌、各放了几次。用在「我听过 XXX 吗」「XXX 的歌我听得多吗」这类问题。"""
    return _run_sql(
        "SELECT name, total_count, total_rank FROM songs "
        "WHERE artists LIKE ? ORDER BY total_count DESC",
        (f"%{singer}%",),
    )


@tool
def song_stats(name: str) -> str:
    """查某一首歌我放了几次、排第几。用在「某首歌放了几次」「某首歌什么水平」这类问题。"""
    return _run_sql(
        "SELECT name, artists, total_count, total_rank, week_count FROM songs WHERE name LIKE ?",
        (f"%{name}%",),
    )


@tool
def search_songs(question: str) -> str:
    """按语义（风格/情绪）检索我的听歌记录。适合模糊描述，如"我听过很丧的歌吗"
    "有没有治愈的歌"；不适合精确查询（那用 most_played / songs_by_singer / song_stats）。"""
    docs = vectorstore.similarity_search_with_relevance_scores(_expand_query(question), k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的歌"
    return "\n".join(f"· {d.page_content}（相似度 {s:.3f}）" for d, s in hits)


@tool
def chat_with(partner: str, limit: int = 10) -> str:
    """查我和某个聊天对象最近聊了什么。partner 是对方昵称或备注。
    用在「我和张三聊了什么」「我和某人聊过吗」这类问题。"""
    return _run_sql(
        "SELECT sender, content, msg_time FROM messages "
        "WHERE chat_partner LIKE ? ORDER BY msg_time DESC LIMIT ?",
        (f"%{partner}%", limit),
    )


@tool
def search_messages(keyword: str, limit: int = 10) -> str:
    """按精确关键词搜聊天记录，看谁在什么时候说过含这个词的话。
    用在你知道确切用词时，如「谁说过内推」；拿不准用词就用 search_chat 语义检索。"""
    return _run_sql(
        "SELECT sender, chat_partner, content, msg_time FROM messages "
        "WHERE content LIKE ? ORDER BY msg_time DESC LIMIT ?",
        (f"%{keyword}%", limit),
    )


@tool
def search_chat(question: str) -> str:
    """按语义（话题/内容）检索我的聊天记录。适合模糊问题，如"我记得谁提过找工作的事"
    "关于考研我们聊过什么"；不适合精确查询（那用 chat_with / search_messages）。"""
    docs = chat_vectorstore.similarity_search_with_relevance_scores(_expand_query(question), k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的聊天记录"
    return "\n".join(
        f"· {d.page_content}（{d.metadata.get('msg_time', '')}，相似度 {s:.3f}）"
        for d, s in hits)


agent = create_agent(
    model,
    [most_played, recent_played, songs_by_singer, song_stats,
     search_songs, chat_with, search_messages, search_chat],
    checkpointer=MemorySaver(),
    system_prompt=(
        "你是我的个人知识库助手。我的数据有两类：\n"
        "【听歌记录】\n"
        "- 精确问题：最常听什么→most_played、最近在听→recent_played、"
        "听过某歌手吗→songs_by_singer、某首歌放了几次→song_stats\n"
        "- 模糊/风格问题（很丧、治愈、燃、适合什么场景）→ search_songs 语义检索\n"
        "【聊天记录】\n"
        "- 精确问题：我和谁聊了什么→chat_with、按关键词找某句话→search_messages\n"
        "- 模糊/话题问题（我记得谁提过某件事、关于某话题聊了什么）→ search_chat 语义检索\n"
        "查不到就说没查到，不要编。\n"
        "· 一次工具调用能拿到答案就立刻回答，不要为了确认反复调用工具。\n"
        "· 回答尽量引用具体记录（歌名/聊天对象/时间）；检索结果不完整或拿不准时明说，不要补全。"
    ),
)


if __name__ == "__main__":
    conversions = {}
    current = None
    while True:
        question = input("你：").strip()
        if question.lower() in ["/exit", "/quit"]:
            break
        elif question.lower() in ["/new", "reset"]:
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
