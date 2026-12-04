# 项目学习清单（3 天吃透）

> 目标：不要求每行代码亲手写，但要能回答五个问题：
> 1. 这个项目解决什么问题？
> 2. 一次请求怎么走？
> 3. 每个模块为什么存在？
> 4. 关键失败怎么处理？
> 5. 哪些地方有取舍和局限？
>
> 完成标准：不看代码能画流程图 + 讲 3 分钟 + 现场改一个小需求。

## 先记住这张图

```
浏览器 / CLI / MCP 宿主
        │
        ├─ service.py（FastAPI）
        ├─ agent.py（CLI）
        └─ mcp_server.py（MCP）
                │
        ┌───────┴────────┐
        │                │
   任务型请求         普通问答
        │                │
 task_engine.py     LangGraph Agent
 槽位 + DAG + 确认    9 个工具
        │                │
        └───────┬────────┘
                │
             core.py
        SQLite / FAISS
                │
   memory_store.py（长期记忆注入）
   resilience.py（错误分类 / 重试 / 审计）
   checkpoints.sqlite（状态快照）
```

**四份数据，别混：**

| 文件 | 存什么 |
|---|---|
| `kb.db` | `songs`（听歌）、`messages`（聊天） |
| `tasks.sqlite` | `tasks`（任务状态）、`reminders`（提醒） |
| `memory.sqlite` | `preferences`（用户偏好，长期记忆） |
| `checkpoints.sqlite` | LangGraph 每一步的执行快照 |

---

## Day 1：跑起来 + 全局流程

- [ ] **1-1 跑测试**：`python -m pytest`，确认 41 个用例通过。
- [ ] **1-2（可选）生成示例数据**：`python scripts/seed_demo.py`；本机已有 `kb.db` 可跳过。
- [ ] **1-3 起服务**：`uvicorn service:app --host 127.0.0.1 --port 8000`（默认用 `kb.db`；用 demo 库时加 `KB_DB_PATH=demo.db`）。
- [ ] **1-4 打开 Web**：`http://127.0.0.1:8000`，依次问：
  - “我最常听什么歌？”（SQL）
  - “有没有适合运动时听的歌？”（语义检索）
  - “提醒我明天下午三点交材料”（任务型，需确认）
- [ ] **1-5 画请求流**：从 `web/index.html` 的 `fetch` → `service.py` 的 `/api/chat` → 任务引擎或 Agent。
- [ ] **1-6 读出 9 个工具**：`most_played`、`recent_played`、`songs_by_singer`、`song_stats`、`search_songs`、`chat_with`、`search_messages`、`recent_chats`、`search_chat`。
- [ ] **1-7 回答**：精确问题为什么走 SQL？模糊问题为什么走 FAISS？
- [ ] **1-8 回答**：为什么同一套 `core.py` 同时接 LangChain 和 MCP？

**完成标准**：不看代码画图，讲清“普通问答”和“任务型请求”两条路的区别。

---

## Day 2：任务引擎 + 写操作 + 长期记忆

- [ ] **2-1 跑离线 demo**：`python -X utf8 demo_tasks.py`，观察槽位、DAG、确认。
- [ ] **2-2 读 `task_engine.py`**：
  - 任务状态：`pending / running / done / failed / canceled`
  - `pending_action` 是什么
  - `task_id` 唯一约束怎么防重复确认
  - `action_id` 怎么防“确认到旧操作”
- [ ] **2-3 读 `memory_store.py`**：偏好确认后写入；Middleware 如何注入系统提示。
- [ ] **2-4 读 `service.py` 路由**：`/api/chat`、`/api/tasks`、`/api/memory`、`/api/reminders`。
- [ ] **2-5 画出三张表的关系**：`tasks` → `reminders`，`preferences` 独立。
- [ ] **2-6 回答**：为什么写操作必须确认？重复确认怎么幂等？确认旧操作怎么防？
- [ ] **2-7 回答**：长期记忆和 checkpoint 的区别是什么？

**完成标准**：讲清“提醒我明天下午三点交材料”从一句话到落库的完整链路。

---

## Day 3：可靠性 + 测试 + 评测 + 叙事

- [ ] **3-1 读 `resilience.py`**：错误分类、指数退避、`Retry-After`、缓存、审计。
- [ ] **3-2 读 `message_store.py`**：`msg_uid` 幂等去重。
- [ ] **3-3 用测试当文档**：挑 3 个测试，讲它们分别保护什么。
- [ ] **3-4 跑评测**：`evaluate.py` / `eval_agent.py`，理解 MRR / Recall / 工具 / 参数 / 任务成功率。
- [ ] **3-5 读 `docs/代码导读与面试问答.md` 的三个故事**：提醒任务、长期记忆、周报。
- [ ] **3-6 准备 30 秒 / 2 分钟项目介绍**。
- [ ] **3-7 现场改一个小需求**：加一个工具或一个测试，跑通。
- [ ] **3-8 列 3 个局限**：单进程、数据规模、评测样本、写操作范围。

**完成标准**：能回答“失败怎么办、怎么证明变好、哪里还不够”。

---

## 之后再做（不要提前）

- [ ] 简历定稿
- [ ] 脱敏公开仓库 / 一页 PDF / 3 分钟视频
- [ ] 投递 + 模拟面试

## 每天固定

- 期末前：30~45 分钟项目学习。
- 考完后：项目学习 1 小时 + LeetCode 2 题。
- 每完成一项，用自己的话写 2~3 句“为什么”，不要只打勾。
