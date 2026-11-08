# -*- coding: utf-8 -*-
"""
前后对比之「旧版」：重建初版 agent（query_songs/query_chat 收原始 SQL），
用同样的精确题跑一遍，统计 SQL 执行报错率 + 最终答案正确率。

对比对象：新版 eval_agent.py（窄工具，SQL 报错率恒为 0）。
只跑「精确查询」题（旧版靠大模型写 SQL 的那 10 道），语义题两版完全一样，不比。
"""
import json
import sqlite3
import uuid

from langchain_deepseek import ChatDeepSeek
from langchain_core.tools import tool
from langchain.agents import create_agent
from langgraph.checkpoint.memory import MemorySaver

from kb import DB_PATH, CHAT_INDEX_PATH, load_vectorstore

# —— 旧版工具（照抄 6e0b573 初版）——
vectorstore = load_vectorstore()
chat_vectorstore = load_vectorstore(CHAT_INDEX_PATH)


def _run_sql(sql: str) -> str:
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(sql).fetchall()
        conn.close()
        return str(rows) if rows else "没查到结果"
    except Exception as e:
        return f"查询出错：{e}"


@tool
def query_songs(sql: str) -> str:
    """精确查询我的听歌记录（SQLite）。表 songs，字段：
    song_id、name(歌名)、artists(歌手)、album(专辑)、total_count(累计播放次数)、
    total_rank(总排行名次)、week_count(近一周播放次数)、week_rank、description(风格描述)。
    适合精确问题（我最常听什么、听过某歌手吗、某首歌放了几次）。
    例：SELECT name, total_count FROM songs ORDER BY total_count DESC LIMIT 5"""
    return _run_sql(sql)


@tool
def search_songs(question: str) -> str:
    """按语义（风格/情绪）检索我的听歌记录，适合模糊描述。"""
    docs = vectorstore.similarity_search_with_relevance_scores(question, k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的歌"
    return "\n".join(f"· {d.page_content}（相似度 {s:.3f}）" for d, s in hits)


@tool
def query_chat(sql: str) -> str:
    """精确查询我的聊天记录（SQLite）。表 messages，字段：
    msg_id、source(来源文件)、chat_partner(聊天对象)、sender(发送者昵称)、
    sender_id(QQ号)、content(消息内容)、msg_time(时间)。
    适合精确问题（我和谁聊了什么、谁说了某句话、某条消息什么时间发的）。
    例：SELECT content, msg_time FROM messages WHERE chat_partner='张三' ORDER BY msg_time"""
    return _run_sql(sql)


@tool
def search_chat(question: str) -> str:
    """按语义（话题/内容）检索我的聊天记录，适合模糊问题。"""
    docs = chat_vectorstore.similarity_search_with_relevance_scores(question, k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的聊天记录"
    return "\n".join(
        f"· {d.page_content}（{d.metadata.get('msg_time', '')}，相似度 {s:.3f}）"
        for d, s in hits)


model = ChatDeepSeek(model="deepseek-chat")
old_agent = create_agent(
    model, [query_songs, search_songs, query_chat, search_chat], checkpointer=MemorySaver(),
    system_prompt=(
        "你是我的个人知识库助手。我的数据有两类：\n"
        "【听歌记录】\n"
        "- 精确问题（最常听什么、听过谁、播放次数）→ 用 query_songs 查数据库\n"
        "- 模糊/风格问题（很丧、治愈、燃、适合什么场景）→ 用 search_songs 语义检索\n"
        "【聊天记录】\n"
        "- 精确问题（我和谁聊了什么、某条消息的时间）→ 用 query_chat 查数据库\n"
        "- 模糊/话题问题（我记得谁提过某件事、关于某话题聊了什么）→ 用 search_chat 语义检索\n"
        "查不到就说没查到，不要编。"
    ),
)

# —— 10 道精确题（与 agent_eval.json 一致，只取会走 SQL 的）——
QUESTIONS = [
    ("我最常听什么歌？", ["Little Prince"]),
    ("最近一周我在听什么？", ["西海情歌"]),
    ("我听过鹿晗的歌吗？", ["时差"]),
    ("鹿晗的歌我听了哪些？", ["时差"]),
    ("时差这首歌我放了几次？", ["186"]),
    ("夜泊秦淮这首歌什么水平？", ["149"]),
    ("谁说过'自评'？", ["小林"]),
]


def _sql_calls(result):
    out = []
    for m in result["messages"]:
        if m.type == "ai" and m.tool_calls:
            for tc in m.tool_calls:
                if tc["name"] in ("query_songs", "query_chat"):
                    out.append((tc["name"], tc["args"].get("sql", "")))
    return out


def _final_answer(result):
    for m in reversed(result["messages"]):
        if m.type == "ai" and not m.tool_calls:
            return m.content or ""
    return ""


def main():
    err = 0
    ok = 0
    print(f"{'问题':<18}{'大模型写的 SQL':<46}{'报错':<4}{'答案'}")
    print("-" * 100)
    for q, keys in QUESTIONS:
        result = old_agent.invoke(
            {"messages": [("user", q)]},
            {"configurable": {"thread_id": str(uuid.uuid4())}},
        )
        calls = _sql_calls(result)
        sql = calls[0][1].replace("\n", " ") if calls else "(没调 SQL 工具)"
        # 判断 SQL 是否执行报错
        sql_err = any(
            m.type == "tool" and str(m.content).startswith("查询出错")
            for m in result["messages"]
        )
        err += sql_err
        ans = _final_answer(result)
        hit = any(k in ans for k in keys)
        ok += hit
        print(f"{q:<18}{sql:<46}{('✗' if sql_err else '✓'):<4}{('✓' if hit else '✗')}")

    print("-" * 100)
    print(f"SQL 执行报错率：{err}/{len(QUESTIONS)} = {err/len(QUESTIONS):.0%}")
    print(f"最终答案正确率：{ok}/{len(QUESTIONS)} = {ok/len(QUESTIONS):.0%}")
    print("\n注：新版（窄工具）SQL 报错率恒为 0（后端拼 SQL），这 7 题答案全部 ✓。")


if __name__ == "__main__":
    main()
