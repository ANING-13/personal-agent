import allure
import pytest

from memory_store import MemoryMiddleware, PreferenceStore


@allure.epic("个人数据 Agent")
@allure.feature("长期记忆")
@allure.story("读写")
@allure.title("空记忆不生成提示")
def test_empty_store_renders_empty_prompt(tmp_path):
    store = PreferenceStore(str(tmp_path / "memory.sqlite"))
    assert store.list() == []
    assert store.render_prompt() == ""


@allure.epic("个人数据 Agent")
@allure.feature("长期记忆")
@allure.story("读写")
@allure.title("同 key 覆盖并更新来源")
def test_upsert_overwrites_and_lists(tmp_path):
    store = PreferenceStore(str(tmp_path / "memory.sqlite"))
    store.upsert("音乐偏好", "喜欢民谣", source_task="t1")
    store.upsert("音乐偏好", "睡前听安静的歌", source_task="t2")

    items = store.list()
    assert len(items) == 1
    assert items[0]["value"] == "睡前听安静的歌"
    assert items[0]["source_task"] == "t2"
    assert "音乐偏好" in store.render_prompt()


@allure.epic("个人数据 Agent")
@allure.feature("长期记忆")
@allure.story("校验")
@allure.title("删除返回值与空值校验")
def test_delete_and_validation(tmp_path):
    store = PreferenceStore(str(tmp_path / "memory.sqlite"))
    store.upsert("作息", "晚上 11 点前睡")

    assert store.delete("作息") is True
    assert store.delete("作息") is False
    assert store.list() == []

    with pytest.raises(ValueError):
        store.upsert("", "value")
    with pytest.raises(ValueError):
        store.upsert("key", "")


@allure.epic("个人数据 Agent")
@allure.feature("长期记忆")
@allure.story("Middleware 注入")
@allure.title("偏好注入 system message")
def test_middleware_injects_memory_into_system_message(tmp_path):
    from langchain.agents.middleware import ModelRequest
    from langchain_core.messages import HumanMessage, SystemMessage

    store = PreferenceStore(str(tmp_path / "memory.sqlite"))
    store.upsert("音乐偏好", "睡前听安静的歌")

    request = ModelRequest(
        model=object(),
        messages=[HumanMessage("你好")],
        system_message=SystemMessage("基础提示"),
    )
    seen = {}

    def handler(req):
        seen["system"] = req.system_message.content
        return "ok"

    assert MemoryMiddleware(store).wrap_model_call(request, handler) == "ok"
    assert "基础提示" in seen["system"]
    assert "音乐偏好" in seen["system"]
    assert "睡前听安静的歌" in seen["system"]
