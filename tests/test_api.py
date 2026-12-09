from datetime import datetime

import allure
import pytest
from fastapi.testclient import TestClient

import service
from memory_store import PreferenceStore
from task_engine import TaskEngine

NOW = datetime(2026, 12, 2, 10, 0)


@pytest.fixture
def app_client(tmp_path):
    engine = TaskEngine(
        str(tmp_path / "tasks.sqlite"),
        memory=PreferenceStore(str(tmp_path / "memory.sqlite")),
        now_fn=lambda: NOW,
    )
    app = service.create_app(task_engine=engine, memory_store=engine.memory)
    return TestClient(app), engine


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("健康检查")
@allure.title("健康检查与静态首页")
def test_health_and_static(app_client):
    client, _ = app_client
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert "task_db" in health.json()["data"]

    index = client.get("/")
    assert index.status_code == 200
    assert "Personal Data Agent" in index.text


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("提醒流程")
@allure.title("HTTP 提醒全流程与幂等")
@allure.severity(allure.severity_level.CRITICAL)
def test_reminder_flow_over_http(app_client):
    client, engine = app_client

    r1 = client.post("/api/chat", json={"message": "提醒我交实习简历"})
    assert r1.status_code == 200
    body = r1.json()
    assert body["mode"] == "task"
    assert body["task"]["status"] == "collecting"
    thread_id = body["thread_id"]

    r2 = client.post("/api/chat", json={"message": "明天下午3点", "thread_id": thread_id})
    body = r2.json()
    assert body["task"]["status"] == "awaiting_confirmation"
    pending = body["pending_action"]
    assert pending["tool"] == "create_reminder"
    task_id = body["task"]["task_id"]

    # 确认前没有写提醒
    assert client.get("/api/reminders", params={"thread_id": thread_id}).json()["reminders"] == []

    r3 = client.post(f"/api/tasks/{task_id}/confirm",
                     json={"approved": True, "action_id": pending["action_id"]})
    assert r3.status_code == 200
    assert r3.json()["task"]["status"] == "done"
    assert len(r3.json()["reminders"]) == 1

    # 重复确认幂等
    r4 = client.post(f"/api/tasks/{task_id}/confirm",
                     json={"approved": True, "action_id": pending["action_id"]})
    assert r4.status_code == 200
    assert len(r4.json()["reminders"]) == 1


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("提醒流程")
@allure.title("错误 action_id 返回 409")
@allure.severity(allure.severity_level.CRITICAL)
def test_confirm_action_id_mismatch_returns_409(app_client):
    client, _ = app_client
    r1 = client.post("/api/chat", json={"message": "提醒我明天下午3点交简历"})
    body = r1.json()
    task_id = body["task"]["task_id"]
    r2 = client.post(f"/api/tasks/{task_id}/confirm",
                     json={"approved": True, "action_id": "wrong"})
    assert r2.status_code == 409


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("提醒流程")
@allure.title("通过聊天回复“确认”")
def test_confirm_via_chat_message(app_client):
    client, engine = app_client
    r1 = client.post("/api/chat", json={"message": "提醒我明天下午3点交简历"})
    thread_id = r1.json()["thread_id"]
    assert r1.json()["task"]["status"] == "awaiting_confirmation"

    r2 = client.post("/api/chat", json={"message": "确认", "thread_id": thread_id})
    assert r2.status_code == 200
    assert r2.json()["task"]["status"] == "done"
    assert len(engine.store.list_reminders(thread_id)) == 1


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("记忆接口")
@allure.title("记忆列表、提示预览与删除")
def test_memory_list_and_delete(app_client):
    client, engine = app_client
    r1 = client.post("/api/chat", json={"message": "记住：音乐偏好=睡前听安静的歌"})
    pending = r1.json()["pending_action"]
    task_id = r1.json()["task"]["task_id"]
    client.post(f"/api/tasks/{task_id}/confirm",
                json={"approved": True, "action_id": pending["action_id"]})

    mem = client.get("/api/memory").json()
    assert len(mem["items"]) == 1
    assert "音乐偏好" in mem["prompt_preview"]

    deleted = client.delete("/api/memory/音乐偏好")
    assert deleted.status_code == 200
    assert client.get("/api/memory").json()["items"] == []


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("Agent 兜底")
@allure.title("Agent 路径返回回复与工具轨迹")
def test_agent_fallback(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(
        service, "_invoke_agent",
        lambda thread_id, message: ("最常听 A", [{"name": "most_played", "args": {"limit": 5}}]),
    )
    r = client.post("/api/chat", json={"message": "我最常听什么歌"})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "agent"
    assert body["reply"] == "最常听 A"
    assert body["tool_calls"][0]["name"] == "most_played"


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("Agent 兜底")
@allure.title("LLM 不可用返回 503，任务仍可用")
@allure.severity(allure.severity_level.CRITICAL)
def test_agent_unavailable_returns_503_but_tasks_still_work(app_client, monkeypatch):
    client, _ = app_client
    monkeypatch.setattr(service, "_agent_available", lambda: False)

    r = client.post("/api/chat", json={"message": "我最常听什么歌"})
    assert r.status_code == 503
    assert "DEEPSEEK_API_KEY" in r.json()["detail"]

    # 任务模式不依赖 LLM
    r = client.post("/api/chat", json={"message": "提醒我交简历"})
    assert r.status_code == 200
    assert r.json()["mode"] == "task"


@allure.epic("个人数据 Agent")
@allure.feature("HTTP API")
@allure.story("线程查询")
@allure.title("线程与任务列表接口")
def test_thread_endpoint(app_client):
    client, _ = app_client
    r = client.post("/api/chat", json={"message": "提醒我交简历"})
    thread_id = r.json()["thread_id"]

    thread = client.get(f"/api/threads/{thread_id}").json()
    assert thread["active_task"]["thread_id"] == thread_id
    assert len(thread["tasks"]) == 1
    assert client.get("/api/tasks").status_code == 200
