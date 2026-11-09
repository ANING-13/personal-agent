# -*- coding: utf-8 -*-
"""
共享的数据访问逻辑：agent.py（LangChain 工具）和 mcp_server.py（MCP 工具）共用。

把「查什么」的真逻辑抽到这里，两处只做各自的协议包装（@tool / @mcp.tool），
避免 SQL 和向量检索逻辑复制两份。
"""
import sqlite3
from langchain_deepseek import ChatDeepSeek

from kb import DB_PATH, CHAT_INDEX_PATH, load_vectorstore

# 加载向量库（build_index.py / build_chat_index.py 生成的）
vectorstore = load_vectorstore()                        # 听歌向量库（song_index）
chat_vectorstore = load_vectorstore(CHAT_INDEX_PATH)    # 聊天向量库（chat_index）

model = ChatDeepSeek(model="deepseek-chat")


def _run_sql(sql: str, params: tuple = ()) -> str:
    """执行参数化 SQL（? 占位符），返回结果字符串。所有精确查询共用。"""
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return str(rows) if rows else "没查到结果"
    except Exception as e:
        return f"查询出错：{e}"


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


# —— 听歌精确查询 ——
def get_most_played(limit: int = 5) -> str:
    return _run_sql(
        "SELECT name, artists, total_count FROM songs ORDER BY total_count DESC LIMIT ?",
        (limit,),
    )


def get_recent_played(limit: int = 5) -> str:
    return _run_sql(
        "SELECT name, artists, week_count FROM songs "
        "WHERE week_count IS NOT NULL ORDER BY week_count DESC LIMIT ?",
        (limit,),
    )


def get_songs_by_singer(singer: str) -> str:
    return _run_sql(
        "SELECT name, total_count, total_rank FROM songs "
        "WHERE artists LIKE ? ORDER BY total_count DESC",
        (f"%{singer}%",),
    )


def get_song_stats(name: str) -> str:
    return _run_sql(
        "SELECT name, artists, total_count, total_rank, week_count FROM songs WHERE name LIKE ?",
        (f"%{name}%",),
    )


# —— 听歌语义检索 ——
def search_songs_semantic(question: str) -> str:
    docs = vectorstore.similarity_search_with_relevance_scores(_expand_query(question), k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的歌"
    return "\n".join(f"· {d.page_content}（相似度 {s:.3f}）" for d, s in hits)


# —— 聊天精确查询 ——
def get_chat_with(partner: str, limit: int = 10) -> str:
    return _run_sql(
        "SELECT sender, content, msg_time FROM messages "
        "WHERE chat_partner LIKE ? ORDER BY msg_time DESC LIMIT ?",
        (f"%{partner}%", limit),
    )


def search_messages_kw(keyword: str, limit: int = 10) -> str:
    return _run_sql(
        "SELECT sender, chat_partner, content, msg_time FROM messages "
        "WHERE content LIKE ? ORDER BY msg_time DESC LIMIT ?",
        (f"%{keyword}%", limit),
    )


# —— 聊天语义检索 ——
def search_chat_semantic(question: str) -> str:
    docs = chat_vectorstore.similarity_search_with_relevance_scores(_expand_query(question), k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的聊天记录"
    return "\n".join(
        f"· {d.page_content}（{d.metadata.get('msg_time', '')}，相似度 {s:.3f}）"
        for d, s in hits)
