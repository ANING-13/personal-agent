# -*- coding: utf-8 -*-
"""
共享的数据访问逻辑：agent.py（LangChain 工具）和 mcp_server.py（MCP 工具）共用。

把「查什么」的真逻辑抽到这里，两处只做各自的协议包装（@tool / @mcp.tool），
避免 SQL 和向量检索逻辑复制两份。

所有对外查询都经过 resilience.call_with_retry，它提供：
错误分类（暂时性 vs 确定性）→ 指数退避重试 → 幂等缓存 → 审计日志。
"""
import sqlite3
from functools import lru_cache

from langchain_deepseek import ChatDeepSeek

from kb import DB_PATH, CHAT_INDEX_PATH, load_vectorstore
from resilience import call_with_retry

# 懒加载向量库：import core 不再要求索引已存在。
# 索引缺失时，错误会在真正调用检索工具时抛出，被 call_with_retry 归类为确定性错误。
# max_retries=0：embedding 请求都在 call_with_retry 包裹的查询里，
# 关掉 SDK 内部重试，避免「外层 3 次 × SDK 3 次」放大成 9 次 HTTP 请求。
@lru_cache(maxsize=1)
def _song_store():
    return load_vectorstore(max_retries=0)


@lru_cache(maxsize=1)
def _chat_store():
    return load_vectorstore(CHAT_INDEX_PATH, max_retries=0)

@lru_cache(maxsize=1)
def get_model() -> ChatDeepSeek:
    """懒加载对话模型。

    import core 时不要求 DEEPSEEK_API_KEY 存在：Web 服务可以先启动，
    任务引擎 / 记忆管理不依赖 LLM；只有真正发起普通对话时才需要密钥。
    """
    return ChatDeepSeek(model="deepseek-chat")


def _query(sql: str, params: tuple = ()) -> str:
    """真正执行参数化 SQL（? 占位符）。异常往上抛，由 call_with_retry 统一分类/重试。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()          # 放在 finally：异常时也一定释放连接，避免句柄泄漏
    return str(rows) if rows else "没查到结果"


def _run_sql(sql: str, params: tuple = (), name: str = "sql") -> str:
    return call_with_retry(name, _query, sql, params)


def _expand_query(question: str) -> str:
    """把场景化问题改写成关键词密集的检索查询（补近义词/场景词），提高向量召回。

    非关键路径：改写失败就降级用原句检索，不能让整个检索失败。
    """
    prompt = (
        "把下面这句话改写成用于向量检索的简短查询：保留原意、补充近义词和场景关键词，"
        "只输出改写后的查询，不要解释。\n原句：" + question
    )
    try:
        resp = call_with_retry("expand_query", get_model().invoke, prompt,
                               max_attempts=2, raise_on_failure=True)
        return (resp.content or question).strip() or question
    except Exception:
        return question


# —— 听歌精确查询 ——
def get_most_played(limit: int = 5) -> str:
    return _run_sql(
        "SELECT name, artists, total_count FROM songs ORDER BY total_count DESC LIMIT ?",
        (limit,), name="most_played",
    )


def get_top_singers(limit: int = 5) -> str:
    """按歌手聚合累计播放次数（Top N）。

    合唱曲的 artists 形如「鹿晗/黄子韬」，直接 GROUP BY artists 会把它单独成组，
    导致主歌手的累计次数少算（鹿晗 371 漏掉《敏感》的 159）。这里用递归 CTE
    先按「/」拆开每位歌手，再按歌手 SUM —— 同一首合唱对每位参与者各计一次。
    """
    return _run_sql(
        """
        WITH RECURSIVE split(artist, rest, total_count) AS (
            SELECT '', artists || '/', total_count
            FROM songs
            WHERE artists IS NOT NULL AND artists <> ''
            UNION ALL
            SELECT trim(substr(rest, 1, instr(rest, '/') - 1)),
                   substr(rest, instr(rest, '/') + 1),
                   total_count
            FROM split
            WHERE rest <> ''
        )
        SELECT artist, SUM(total_count) AS singer_count, COUNT(*) AS song_count
        FROM split
        WHERE artist <> ''
        GROUP BY artist
        ORDER BY singer_count DESC
        LIMIT ?
        """,
        (limit,), name="top_singers",
    )


def get_recent_played(limit: int = 5) -> str:
    return _run_sql(
        "SELECT name, artists, week_count FROM songs "
        "WHERE week_count IS NOT NULL ORDER BY week_count DESC LIMIT ?",
        (limit,), name="recent_played",
    )


def get_songs_by_singer(singer: str) -> str:
    return _run_sql(
        "SELECT name, total_count, total_rank FROM songs "
        "WHERE artists LIKE ? ORDER BY total_count DESC",
        (f"%{singer}%",), name="songs_by_singer",
    )


def get_song_stats(name: str) -> str:
    return _run_sql(
        "SELECT name, artists, total_count, total_rank, week_count FROM songs WHERE name LIKE ?",
        (f"%{name}%",), name="song_stats",
    )


# —— 听歌语义检索 ——
def _search_songs_impl(question: str) -> str:
    docs = _song_store().similarity_search_with_relevance_scores(_expand_query(question), k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的歌"
    return "\n".join(f"· {d.page_content}（相似度 {s:.3f}）" for d, s in hits)


def search_songs_semantic(question: str) -> str:
    return call_with_retry("search_songs_semantic", _search_songs_impl, question)


# —— 聊天精确查询 ——
def get_chat_with(partner: str, limit: int = 10) -> str:
    return _run_sql(
        "SELECT sender, content, msg_time FROM messages "
        "WHERE chat_partner LIKE ? ORDER BY msg_time DESC LIMIT ?",
        (f"%{partner}%", limit), name="chat_with",
    )


def search_messages_kw(keyword: str, limit: int = 10) -> str:
    return _run_sql(
        "SELECT sender, chat_partner, content, msg_time FROM messages "
        "WHERE content LIKE ? ORDER BY msg_time DESC LIMIT ?",
        (f"%{keyword}%", limit), name="search_messages",
    )


def get_recent_chat_partners(limit: int = 5) -> str:
    """最近和哪些聊天对象聊过、各多少条、最后一次是什么时候。

    周报 / 回顾类任务需要「对象维度」的聚合；单条 search_messages 做不到。
    """
    return _run_sql(
        "SELECT chat_partner, COUNT(*) AS msg_count, MAX(msg_time) AS last_time "
        "FROM messages GROUP BY chat_partner ORDER BY last_time DESC LIMIT ?",
        (limit,), name="recent_chats",
    )


# —— 聊天语义检索 ——
def _search_chat_impl(question: str) -> str:
    docs = _chat_store().similarity_search_with_relevance_scores(_expand_query(question), k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的聊天记录"
    return "\n".join(
        f"· {d.page_content}（{d.metadata.get('msg_time', '')}，相似度 {s:.3f}）"
        for d, s in hits)


def search_chat_semantic(question: str) -> str:
    return call_with_retry("search_chat_semantic", _search_chat_impl, question)
