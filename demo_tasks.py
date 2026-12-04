# -*- coding: utf-8 -*-
"""离线演示：多轮槽位 + DAG + 写操作确认 + 长期记忆（不需要 LLM）。

用法：
    python -X utf8 demo_tasks.py

脚本用临时 SQLite，不会污染项目里的 tasks.sqlite / memory.sqlite。
"""
import os
import shutil
import tempfile
from datetime import datetime

from memory_store import PreferenceStore
from task_engine import TaskEngine

_TMP = tempfile.mkdtemp(prefix="personal-agent-task-demo-")


def show(turn, title):
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")
    print(turn.reply)
    task = turn.task
    if not task:
        return
    print(f"\n状态：{task['status']}")
    print(f"槽位：{task['slots']}")
    print("DAG：")
    for step in task["steps"]:
        if step.get("requires_confirmation") and step["status"] == "pending":
            flag = "需确认"
        else:
            flag = step["status"]
        print(f"  [{flag}] {step['label']}")


def main():
    memory = PreferenceStore(os.path.join(_TMP, "memory.sqlite"))
    engine = TaskEngine(os.path.join(_TMP, "tasks.sqlite"), memory=memory)
    now = datetime.now().replace(microsecond=0)

    try:
        show(engine.handle_message("demo-reminder", "提醒我交实习简历", now=now),
             "① 提醒：第一轮只拿到内容，缺时间")
        turn = engine.handle_message("demo-reminder", "明天下午3点", now=now)
        show(turn, "② 第二轮补齐时间 → 任务挂起，等待确认（还没写库）")
        print(f"\n确认前提醒条数：{len(engine.store.list_reminders('demo-reminder'))}")

        task = engine.confirm(turn.task["task_id"], True, now=now)
        show(type("T", (), {"task": task, "reply": engine.reply(task)})(),
             "③ 用户确认 → 执行写步骤 → 提醒落库")
        print(f"确认后提醒条数：{len(engine.store.list_reminders('demo-reminder'))}")

        turn = engine.handle_message("demo-pref", "记住：音乐偏好=睡前听安静的歌", now=now)
        show(turn, "④ 偏好：完整槽位 → 写操作同样先确认")
        print(f"\n确认前长期记忆：{memory.list()}")
        task = engine.confirm(turn.task["task_id"], True, now=now)
        show(type("T", (), {"task": task, "reply": engine.reply(task)})(),
             "⑤ 确认后写入长期记忆")
        print(f"确认后长期记忆：{memory.list()}")
        print("\n注意：普通对话时 MemoryMiddleware 会把这段偏好注入 system prompt。")
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
