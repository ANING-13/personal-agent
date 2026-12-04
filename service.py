# -*- coding: utf-8 -*-
"""FastAPI 服务：把 CLI Agent / 多轮任务引擎 / 长期记忆暴露成 HTTP + Web Demo。

分层：
  · POST /api/chat          统一入口：先交给任务引擎（多轮槽位 + DAG + 确认），
                            不是任务才走普通 Agent（LangGraph + 工具调用）。
  · /api/tasks/...          任务查询、确认、取消；写操作只有确认后才真正落库。
  · /api/memory/...         查看 / 删除长期记忆（新增只走任务确认流程）。
  · /api/reminders          查看已创建的提醒。
  · /                       静态 Web Demo（web/index.html）。

并发：当前是单进程 demo。Agent 的 SqliteSaver 连接是共享的，所以普通对话用一把全局锁
串行化；任务引擎的“读任务 → 改状态 → 落库”也用一把锁串行，避免同一任务被并发确认。
生产化需要换成连接池 / 队列 / 分布式锁，这一点在 README 的局限里写清楚。
"""
from __future__ import annotations

import logging
import os
import threading
import uuid

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from kb import DB_PATH, INDEX_PATH, CHAT_INDEX_PATH
from memory_store import PreferenceStore, get_default_store
from task_engine import (
    ConfirmationMismatch, TaskEngine, TaskTurn,
)

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(_BASE_DIR, "web")

log = logging.getLogger("personal_agent.service")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = Field(default=None, max_length=128)


class ConfirmRequest(BaseModel):
    approved: bool
    action_id: str | None = Field(default=None, max_length=64)


class AgentUnavailable(Exception):
    """普通 Agent 不可用（通常是没配 LLM 密钥）；任务引擎仍然可用。"""


_agent_lock = threading.Lock()
# 任务引擎的读改写是“取任务 → 改状态 → 落库”，用一把锁把同一进程内的任务操作串起来。
_task_lock = threading.Lock()


def _agent_available() -> bool:
    return bool(os.environ.get("DEEPSEEK_API_KEY"))


def _invoke_agent(thread_id: str, message: str) -> tuple[str, list[dict]]:
    """调用普通 Agent，返回 (最终回答, 本轮工具调用轨迹)。

    懒加载：只有走到这里才 import agent / 初始化模型和 checkpoint。
    """
    if not _agent_available():
        raise AgentUnavailable(
            "未配置 DEEPSEEK_API_KEY，普通对话不可用；"
            "提醒 / 长期记忆 / 周报等任务不依赖 LLM，仍可使用。"
        )
    from agent import get_agent  # 延迟导入：服务启动不需要模型密钥

    with _agent_lock:
        result = get_agent().invoke(
            {"messages": [("user", message)]},
            {"configurable": {"thread_id": thread_id}},
        )

    messages = result.get("messages", [])
    last_user = max(
        (i for i, m in enumerate(messages) if getattr(m, "type", None) == "human"),
        default=-1,
    )
    turn_messages = messages[last_user + 1:]

    tool_calls = []
    reply = ""
    for m in turn_messages:
        if getattr(m, "type", None) == "ai":
            if getattr(m, "tool_calls", None):
                for tc in m.tool_calls:
                    tool_calls.append({
                        "name": tc.get("name"),
                        "args": tc.get("args", {}),
                    })
            elif getattr(m, "content", None):
                reply = str(m.content)
    if not reply:
        for m in reversed(turn_messages):
            if getattr(m, "type", None) == "ai" and getattr(m, "content", None):
                reply = str(m.content)
                break
    return reply or "（模型没有返回文字回答）", tool_calls


def _thread_or_new(thread_id: str | None) -> str:
    if not thread_id:
        return uuid.uuid4().hex
    thread_id = thread_id.strip()
    if not thread_id or len(thread_id) > 128:
        raise HTTPException(status_code=400, detail="thread_id 不合法")
    return thread_id


def _chat_response(thread_id: str, turn: TaskTurn,
                   memory: PreferenceStore, engine: TaskEngine) -> dict:
    task = turn.task
    return {
        "thread_id": thread_id,
        "mode": "task",
        "reply": turn.reply,
        "task": task,
        "pending_action": task.get("pending_action") if task else None,
        "memory": memory.list(),
        "reminders": engine.store.list_reminders(thread_id),
        "tool_calls": [],
    }


def create_app(task_engine: TaskEngine | None = None,
               memory_store: PreferenceStore | None = None) -> FastAPI:
    engine = task_engine or TaskEngine()
    memory = memory_store or getattr(engine, "memory", None) or get_default_store()

    app = FastAPI(
        title="Personal Data Agent",
        version="0.2.0",
        description="多源个人数据 Agent：混合检索 + 多轮任务 + 写操作确认 + 长期记忆",
    )
    app.state.engine = engine
    app.state.memory = memory

    # ------------------------------------------------------------ 健康检查
    @app.get("/api/health")
    def health():
        return {
            "status": "ok",
            "data": {
                "db": DB_PATH,
                "db_exists": os.path.exists(DB_PATH),
                "song_index_exists": os.path.exists(INDEX_PATH),
                "chat_index_exists": os.path.exists(CHAT_INDEX_PATH),
                "task_db": engine.store.db_path,
                "memory_db": memory.db_path,
                "llm_configured": _agent_available(),
            },
        }

    # ------------------------------------------------------------ 聊天
    @app.post("/api/chat")
    def chat(req: ChatRequest):
        thread_id = _thread_or_new(req.thread_id)
        message = req.message.strip()
        if not message:
            raise HTTPException(status_code=400, detail="消息不能为空")

        with _task_lock:
            turn = engine.handle_message(thread_id, message)
        if turn is not None:
            return _chat_response(thread_id, turn, memory, engine)

        try:
            reply, tool_calls = _invoke_agent(thread_id, message)
        except AgentUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:                       # noqa: BLE001
            log.exception("agent invoke failed")
            raise HTTPException(
                status_code=502,
                detail=f"普通对话失败：{type(exc).__name__}: {exc}。"
                       "请检查 DEEPSEEK_API_KEY、网络和模型服务状态。",
            ) from exc

        return {
            "thread_id": thread_id,
            "mode": "agent",
            "reply": reply,
            "task": None,
            "pending_action": None,
            "memory": memory.list(),
            "reminders": engine.store.list_reminders(thread_id),
            "tool_calls": tool_calls,
        }

    # ------------------------------------------------------------ 任务
    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: str):
        task = engine.store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"task": task}

    @app.get("/api/tasks")
    def list_tasks(limit: int = Query(default=50, ge=1, le=200)):
        return {"tasks": engine.store.list_all(limit)}

    @app.get("/api/threads/{thread_id}")
    def get_thread(thread_id: str):
        return {
            "thread_id": thread_id,
            "active_task": engine.store.active_for_thread(thread_id),
            "tasks": engine.store.list_for_thread(thread_id),
            "reminders": engine.store.list_reminders(thread_id),
            "memory": memory.list(),
        }

    @app.post("/api/tasks/{task_id}/confirm")
    def confirm_task(task_id: str, req: ConfirmRequest):
        try:
            with _task_lock:
                task = engine.confirm(task_id, req.approved, action_id=req.action_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc
        except ConfirmationMismatch as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "task": task,
            "pending_action": task.get("pending_action"),
            "reply": engine.reply(task),
            "memory": memory.list(),
            "reminders": engine.store.list_reminders(task["thread_id"]),
        }

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel_task(task_id: str):
        try:
            with _task_lock:
                task = engine.cancel(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc
        return {
            "task": task,
            "pending_action": task.get("pending_action"),
            "reply": engine.reply(task),
            "memory": memory.list(),
            "reminders": engine.store.list_reminders(task["thread_id"]),
        }

    # ------------------------------------------------------------ 长期记忆
    @app.get("/api/memory")
    def list_memory():
        return {
            "items": memory.list(),
            "prompt_preview": memory.render_prompt(),
            "note": "新增记忆请通过对话任务并确认；这里只提供查看和删除。",
        }

    @app.delete("/api/memory/{key:path}")
    def delete_memory(key: str):
        ok = memory.delete(key)
        if not ok:
            raise HTTPException(status_code=404, detail="没有这条偏好")
        return {"deleted": key, "items": memory.list()}

    # ------------------------------------------------------------ 提醒
    @app.get("/api/reminders")
    def list_reminders(thread_id: str | None = Query(default=None, max_length=128)):
        return {"reminders": engine.store.list_reminders(thread_id)}

    # ------------------------------------------------------------ Web Demo
    if os.path.isdir(WEB_DIR):
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(os.path.join(WEB_DIR, "index.html"))

    return app


app = create_app()
