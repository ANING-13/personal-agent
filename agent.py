# -*- coding: utf-8 -*-
"""
个人知识库 Agent：结构化 + 语义 混合检索，多数据源（听歌 + 聊天）。

三个工具，Agent 自动路由：
  · query_songs  —— SQL 精确查听歌记录（"最常听谁""听过鹿晗吗"）
  · search_songs —— 向量语义查听歌（"很丧/治愈的歌"）
  · query_chat   —— SQL 精确查聊天记录（"我和张三聊了什么"）

核心思路「结构化 + 非结构化混合」：精确字段走 SQL，模糊语义走向量。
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


def _run_sql(sql: str) -> str:
    """执行 SQL 并返回结果字符串（query_songs / query_chat 共用）。"""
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
    """按语义（风格/情绪）检索我的听歌记录。适合模糊描述，如"我听过很丧的歌吗"
    "有没有治愈的歌"；不适合精确查询（那用 query_songs）。"""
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
    """按语义（话题/内容）检索我的聊天记录。适合模糊问题，如"我记得谁提过实习内推"
    "关于考研我们聊过什么"；不适合精确查询（那用 query_chat）。"""
    docs = chat_vectorstore.similarity_search_with_relevance_scores(question, k=5)
    hits = [(d, s) for d, s in docs if s > 0]
    if not hits:
        return "没找到语义相关的聊天记录"
    return "\n".join(
        f"· {d.page_content}（{d.metadata.get('msg_time', '')}，相似度 {s:.3f}）"
        for d, s in hits)


model = ChatDeepSeek(model="deepseek-chat")
agent = create_agent(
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
conversions={}
current=None
while True:
    question = input("你：").strip()
    if question.lower() in ["/exit", "/quit"]:
        break
    elif question.lower() in ["/new", "reset"]:
        current = str(uuid.uuid4())
        name=input("请输入对话名称：").strip() 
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
        name=input("请输入要切换的对话名称：").strip()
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
        config = {"configurable": {"thread_id": current }}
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
