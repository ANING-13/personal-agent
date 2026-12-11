# Personal Data Agent

多源个人数据（听歌 / 聊天）的检索与工具编排 Agent：**精确问题走 SQL，模糊问题走向量**；同一套查询逻辑同时暴露为 LangChain function calling、MCP Server、FastAPI / Web Demo。

这不是一个“调 API + 聊天界面”的 demo。项目重点是六件事：**混合检索、窄工具设计、失败处理与状态恢复、多轮任务状态（槽位 + DAG）、写操作确认、长期记忆**，并且每项都有可运行的验证。

## 项目定位

- **数据源**：网易云听歌记录、QQ 聊天记录（可扩展到微信 / 其他 IM）。
- **查询方式**：结构化字段（播放次数、歌手、聊天对象）走 SQLite；风格 / 情绪 / 话题走 FAISS 语义检索。
- **接入方式**：命令行 Agent、MCP Server、HTTP API + Web Demo；Claude Desktop、Cursor 等任意 MCP 宿主都能调用同一套工具。
- **工程重点**：工具调用错误分类与重试、幂等缓存、审计日志、checkpoint 持久化、失败回放、分层评测；多轮任务用显式槽位 + DAG 管理，写操作必须人工确认；用户偏好写入长期记忆并跨线程注入。

## 核心设计

| 决策 | 做法 | 为什么 |
|---|---|---|
| 窄工具，不让模型写 SQL | 9 个单意图工具，模型只填 `singer` / `name` / `limit` 等参数 | 语义口径锁死、`?` 参数化防注入、路由更稳、可单测 |
| 混合检索 | 精确字段走 SQLite，模糊语义走 FAISS + BGE | 两种查询模式各用各的长处，不用向量硬扛精确条件 |
| Query expansion | 检索前用 LLM 把场景话改写成关键词密集的查询 | 修复 query-document 词汇鸿沟（“适合运动” vs “健身/燃/节奏感”） |
| 单一真相源 | `core.py` 放真实查询逻辑，`agent.py` / `mcp_server.py` / `task_engine.py` 只做协议或编排 | 修一次 bug 多处生效；业务层与协议层解耦 |
| 错误先分类 | `resilience.py` 区分暂时性 / 确定性错误 | 暂时性才重试；确定性立即失败；未知错误按确定性处理 |
| Checkpoint + 回放 | LangGraph `SqliteSaver` 每步落盘；按 `checkpoint_id` 从失败前一步继续 | 进程重启可续聊；失败只重跑失败步骤，已成功步骤不重跑 |
| 槽位 + DAG | 任务显式声明必填槽位和步骤依赖；缺什么问什么，状态落 SQLite | 多轮补信息不靠模型自由发挥；步骤依赖可解释、可回放 |
| 写操作确认 | 写步骤执行前挂起，生成 `pending_action`；用户确认后才落库 | 模型不能“说写就写”；确认、幂等和审计都有明确边界 |
| 长期记忆 | 用户确认的偏好写 `memory.sqlite`，每次模型调用前注入系统提示 | 跨 thread、跨进程记住“用户是谁”，不污染对话历史 |
| 分层评测 | 检索层 Recall@k / MRR；Agent 层工具准确率 / 参数准确率 / 任务成功率 | 检索好 ≠ Agent 好，必须分开测 |

## 架构

```mermaid
flowchart LR
    A[网易云 / QQ / 其他数据源] --> B[ingest / sync]
    B --> C[(SQLite kb.db)]
    C --> D[enrich: LLM 补风格/情绪]
    D --> E[build_index: FAISS]
    C --> F[core.py<br/>查询逻辑]
    E --> F
    F --> G[agent.py<br/>LangChain function calling]
    F --> H[mcp_server.py<br/>MCP Server]
    G --> I[CLI]
    H --> J[Claude Desktop / Cursor]
    F --> K[resilience.py<br/>错误分类 / 重试 / 缓存 / 审计]
    G --> L[(checkpoints.sqlite)]
    G --> M[MemoryMiddleware]
    N[task_engine.py<br/>槽位 + DAG + 确认] --> O[(tasks.sqlite)]
    N --> P[(memory.sqlite)]
    N --> F
    Q[service.py<br/>FastAPI] --> N
    Q --> G
    Q --> R[web/index.html<br/>Web Demo]
    M --> P
```

任务引擎和普通 Agent 是两个入口，由 `service.py` 按消息路由：命中“提醒 / 记住偏好 / 周报”等意图走任务引擎，其余交给普通 Agent。两条路径共享 `core.py` 的数据访问和 `memory.sqlite` 的长期记忆。

## 工具

| 工具 | 类型 | 用途 |
|---|---|---|
| `most_played` | SQL | 累计播放 Top N（歌曲 + 按歌手聚合，合唱按 `/` 拆分各计一次） |
| `recent_played` | SQL | 近一周播放 Top N |
| `songs_by_singer` | SQL | 某歌手的歌及播放次数 |
| `song_stats` | SQL | 某首歌的播放次数 / 排名 |
| `search_songs` | 向量 | 按风格 / 情绪检索听歌记录 |
| `chat_with` | SQL | 和某个聊天对象的最近消息 |
| `search_messages` | SQL | 按精确关键词搜聊天记录 |
| `recent_chats` | SQL | 最近和哪些对象聊过、各多少条 |
| `search_chat` | 向量 | 按话题 / 语义检索聊天记录 |

## 快速开始

### 1. 安装

```bash
git clone git@github.com:ANING-13/personal-agent.git
cd personal-agent

python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env    # 填入 DEEPSEEK_API_KEY；语义检索还需要 SILICONFLOW_API_KEY
```

QQ NT 本地库解密是可选能力，需要额外依赖：

```bash
pip install -r requirements-qq.txt
```

### 2. 生成示例数据（不碰真实数据）

```bash
python scripts/seed_demo.py
```

脚本会生成 `demo.db`，包含 12 首虚构歌曲和 16 条虚构聊天，足以演示 SQL 查询、语义检索、MCP 工具列表和任务流程。

### 3. 构建语义索引（可选）

没有 `SILICONFLOW_API_KEY` 时，SQL 查询和任务引擎仍然可用；语义检索工具会返回明确的错误信息。

```bash
# macOS / Linux
KB_DB_PATH=demo.db KB_SONG_INDEX_PATH=demo_song_index python build_index.py
KB_DB_PATH=demo.db KB_CHAT_INDEX_PATH=demo_chat_index python build_chat_index.py

# Windows PowerShell
$env:KB_DB_PATH="demo.db"
$env:KB_SONG_INDEX_PATH="demo_song_index"
$env:KB_CHAT_INDEX_PATH="demo_chat_index"
python build_index.py
python build_chat_index.py
```

### 4. 运行 Agent（CLI）

```bash
# macOS / Linux
KB_DB_PATH=demo.db KB_SONG_INDEX_PATH=demo_song_index KB_CHAT_INDEX_PATH=demo_chat_index python agent.py

# Windows PowerShell
$env:KB_DB_PATH="demo.db"
$env:KB_SONG_INDEX_PATH="demo_song_index"
$env:KB_CHAT_INDEX_PATH="demo_chat_index"
python agent.py
```

进入后先输入 `/new` 创建对话，再提问。

### 5. MCP Server

```bash
python mcp_server.py    # 默认 stdio
```

Claude Desktop 配置示例（路径换成你的绝对路径）：

```json
{
  "mcpServers": {
    "personal-agent": {
      "command": "python",
      "args": ["/absolute/path/to/personal-agent/mcp_server.py"]
    }
  }
}
```

`kb.py` 会按项目目录加载 `.env`，因此 MCP 宿主从任意 cwd 启动都能找到配置。想复用示例数据，在宿主配置里加 `env`：

```json
"env": {
  "KB_DB_PATH": "demo.db",
  "KB_SONG_INDEX_PATH": "demo_song_index",
  "KB_CHAT_INDEX_PATH": "demo_chat_index"
}
```

### 6. HTTP 服务 + Web Demo

```bash
# 可选：用示例数据，避免碰真实 kb.db
# macOS / Linux
KB_DB_PATH=demo.db TASK_DB_PATH=tasks.sqlite MEMORY_DB_PATH=memory.sqlite \
  uvicorn service:app --host 127.0.0.1 --port 8000

# Windows PowerShell
$env:KB_DB_PATH="demo.db"
$env:TASK_DB_PATH="tasks.sqlite"
$env:MEMORY_DB_PATH="memory.sqlite"
uvicorn service:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>。左侧是对话，右侧实时显示任务槽位、DAG 步骤、待确认的写操作、长期记忆和提醒。

- **没有 `DEEPSEEK_API_KEY` 也能启动**：提醒、偏好、周报任务不依赖 LLM；普通对话会返回 503 并提示配置密钥。
- 交互式 API 文档在 <http://127.0.0.1:8000/docs>。

### 7. Docker

```bash
cp .env.example .env    # 填入密钥；不填也能跑任务模式
docker compose up --build
```

打开 <http://localhost:8000>。

Compose 默认：

- 用 `demo.db` 示例数据（`SEED_DEMO=1`），数据持久化在 Docker 命名卷 `pa-data`。
- 任务库、记忆库、checkpoint 都在该卷的 `/app/data/`，容器重启不丢；`docker compose down -v` 会连同数据一起删除。
- 查看容器内数据：`docker compose exec app ls -l /app/data`。
- 想接真实数据：把 `kb.db` 和索引放进容器可访问的路径（或把 compose 的 volume 换成 `./data:/app/data`），把 `SEED_DEMO` 改为 `0`，并按需调整 compose 里的路径环境变量。Linux 上用 bind mount 时注意宿主机目录 UID 与容器内 `appuser` 的权限。

## 多轮任务（槽位 + DAG）与写操作确认

普通 Agent 是一问一答；真实任务经常要跨多轮补信息，而且写操作不能由模型直接执行。任务引擎把这类任务显式建模：

```text
用户：提醒我交实习简历
Agent：【创建提醒】已收集：提醒内容=交实习简历；还需要提醒时间。
用户：明天下午3点
Agent：【待确认】将于 2026-12-03 15:00 提醒你：交实习简历
       这是写操作，确认后才会执行。
用户：确认
Agent：【任务完成】提醒已创建。
```

### 三个内置任务

| 任务 | 类型 | 槽位 | DAG 步骤 |
|---|---|---|---|
| `create_reminder` | 写 | 提醒内容、提醒时间 | 解析时间 → 预览 → **确认后写入** |
| `save_preference` | 写 | 偏好类别、偏好内容 | 整理 → 预览 → **确认后写入长期记忆** |
| `weekly_digest` | 只读 | 无 | 累计 Top / 本周 Top / 最近聊天（三个根节点）→ 汇总 |

`weekly_digest` 的三个查询互不依赖，是 DAG 的并行分支；`compose` 必须等三个都完成。当前调度器按拓扑序同步执行，并行化是明确的下一步优化。周报依赖 `kb.db` 里的听歌 / 聊天数据；没有数据时任务会失败并在步骤里写明原因。

### 状态与幂等

- **两条状态链分开**：`checkpoints.sqlite` 记普通对话的 LangGraph 轨迹；`tasks.sqlite` 记业务任务的槽位 / DAG / 待确认操作。任务状态不依赖 LLM，也不依赖对话 checkpoint。
- **槽位状态落盘**：`tasks.sqlite` 保存 `slots` / `steps` / `status`，进程重启后继续问缺的槽位。
- **写操作挂起**：`requires_confirmation=True` 的步骤不执行，先生成 `pending_action`（含 `action_id`、预览、参数）。
- **确认才落库**：`POST /api/tasks/{id}/confirm` 或回复“确认”；拒绝则任务取消，不产生任何写入。
- **重复确认幂等**：任务状态机 + `reminders.task_id UNIQUE` 保证确认两次也只有一条提醒。
- **防止确认错操作**：确认可携带 `action_id`；与当前待确认操作不一致返回 409。

### 为什么不让 LLM 直接写

写操作是有副作用的边界。让模型自由生成 SQL / 调写接口，出错成本远高于多问一句。这里的取舍是：

- 意图识别与槽位抽取用规则实现，离线可测、行为确定；解析不了就明确反问，不猜时间。
- 写操作必须经过用户确认；确认后的写入用 `task_id` 做幂等键。
- 模型只参与只读查询和自然语言回答，不直接拥有写权限。

### 命令

| 命令 | 作用 |
|---|---|
| `/remind <内容>` | 创建提醒任务（缺槽位会继续问） |
| `/remember <内容>` | 记住偏好任务（确认后写入长期记忆） |
| `/digest` / `/weekly` | 生成本周个人数据周报 |
| `/cancel` | 取消当前任务 |

自然语言同样可用：“提醒我明天下午3点交简历”“记住：音乐偏好=睡前听安静的歌”“帮我做这周的周报”。

任务进行中时，后续消息默认当作槽位回答；想切换话题或放弃，先发 `/cancel`（或在 Web 右侧点「取消任务」）。

离线看完整流程（不需要 LLM，也不碰项目数据库）：

```bash
python -X utf8 demo_tasks.py
```

### HTTP API

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/chat` | 统一入口，返回回复、任务状态、待确认操作、记忆、提醒 |
| GET | `/api/tasks` | 最近任务列表（默认 50 条） |
| GET | `/api/tasks/{task_id}` | 查看任务（槽位、DAG、pending_action） |
| POST | `/api/tasks/{task_id}/confirm` | 确认 / 拒绝写操作 |
| POST | `/api/tasks/{task_id}/cancel` | 取消任务 |
| GET | `/api/threads/{thread_id}` | 某个对话的当前任务、历史任务、提醒、记忆 |
| GET | `/api/memory` | 查看长期记忆与注入预览 |
| DELETE | `/api/memory/{key}` | 删除一条偏好 |
| GET | `/api/reminders` | 查看提醒（可按 `thread_id` 过滤） |
| GET | `/api/health` | 健康检查、数据 / 索引路径、是否配置 LLM |

示例：

```bash
curl -s http://127.0.0.1:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"提醒我交实习简历"}'
```

## 长期记忆

长期记忆只存**用户确认过的偏好**，存在 `memory.sqlite`：

| 字段 | 含义 |
|---|---|
| `key` | 偏好类别，如“音乐偏好”“作息” |
| `value` | 偏好内容 |
| `source_task` | 哪次确认写入的（可追溯） |
| `created_at` / `updated_at` | 时间戳 |

`MemoryMiddleware` 在每次模型调用前读取最新偏好，追加到 system message：

```text
【长期记忆 · 用户偏好（均由用户确认过）】
- 音乐偏好：睡前听安静的歌
回答时遵守这些偏好；没有记录的偏好不要编造。
```

这样做的好处：

- 跨 thread、跨进程生效，不依赖 checkpoint 里的对话历史。
- 偏好更新下一轮立即生效，不用重建 Agent。
- 不把偏好塞进用户消息，不污染对话历史，也不会被 checkpoint 反复累加。

写入只走 `save_preference` 任务并确认；`DELETE /api/memory/{key}` 用于删除。当前是简单 key-value：同 key 后写覆盖先写，不做多值合并、置信度衰减或冲突仲裁。

## 真实数据流水线

| 脚本 | 作用 | 输入 | 输出 |
|---|---|---|---|
| `fetch/fetch_record.js` | 采集网易云听歌记录 | 网易云 API（cookie） | `fetch/record.json` |
| `ingest.py` | 听歌记录清洗入库 | `fetch/record.json` | `kb.db` |
| `ingest_qq.py` | QQ 聊天记录入库（inbox 半自动） | `inbox/*.txt` | `messages` 表 |
| `ingest_qq_nt.py` | QQ NT 本地库解密入库 | 本地 QQ 数据目录 | `messages` 表 |
| `enrich.py` | LLM 生成风格 / 情绪描述 | `kb.db` | `description` 列 |
| `build_index.py` | 歌曲描述向量化 | `kb.db` | `song_index/` |
| `build_chat_index.py` | 聊天消息向量化 | `kb.db` | `chat_index/` |
| `sync.py` | 增量同步（只处理变化部分） | 网易云 API + 旧库 | 新歌入库 / 描述 / 索引 |
| `evaluate.py` | 检索质量评测 | `eval_set.json` | Recall@5 / MRR |
| `eval_agent.py` | Agent 工具调用评测 | `agent_eval.json` | 工具 / 参数 / 任务成功率 |

## 评测

检索层（`evaluate.py`，11 条语义查询）：

| 指标 | 值 | 含义 |
|---|---|---|
| MRR | 0.768 | 7/11 条查询 top-1 就是相关歌 |
| Recall@5 | 0.335 | top-5 平均捞回 1/3 的 gold |

Agent 层（`eval_agent.py`，15 条，9 工具基线，最近一次全量重跑）：

| 指标 | 值 |
|---|---|
| 工具调用准确率 | 15/15 |
| 参数准确率 | 15/15 |
| 任务成功率 | 15/15 |

> 其中「我最常听哪个歌手」曾稳定失败：只查歌曲榜时，《诺言》总榜第 25 永远进不了 Top 20。修复方式是让 `most_played` 同时返回按歌手聚合的榜单，合唱曲按 `/` 拆开后各计一次（否则 `GROUP BY artists` 会把「鹿晗/黄子韬」单独成组，鹿晗少算 159 次）。

> 公开仓库中的 `agent_eval.json` 使用虚构联系人；真实数据评测用本地 `agent_eval.local.json`（已加入 `.gitignore`）：
> `.\.venv\Scripts\python.exe -c "import eval_agent; eval_agent.main('agent_eval.local.json')"`

任务引擎与长期记忆使用 pytest 覆盖（无需 LLM）：槽位跨轮、DAG 顺序、确认前不写、取消、幂等、`action_id` 不匹配、时间解析、记忆注入等。

**评测的诚实局限**：

- 检索集的 gold 按描述关键词取，与描述同源，不是完全独立的人工标注。
- 15 条 Agent 评测样本量偏小，适合发现明显回归，不足以做统计显著性结论。
- 模糊题用 LLM 当裁判，参考答案写“判定标准”而不是“具体答案”，避免假阴性。
- 评测集绑定本地 `kb.db` 的真实数据（歌手、联系人会随入库变化）；重灌数据后要同步更新期望，否则会误报失败。
- 尚未接入 CI 回归阈值；目前靠全量重跑观察工具选择是否跑偏。

## 可靠性

`resilience.py` 是工具调用的统一健壮性层：

- **错误分类**：暂时性（数据库锁、超时、429、408/425/500/502/503/504）可重试；确定性（鉴权、参数、表不存在、429 配额耗尽、501/505/511）立即失败；无法归类按确定性处理。
- **退避**：指数退避 + 抖动；服务端给 `Retry-After` 时以服务端为准，超过本地上限直接快速失败。
- **缓存**：只读工具同参数 N 秒内复用；缓存不等于幂等，写操作仍需幂等键。
- **审计**：`logs/audit.jsonl` 记录工具名、状态、错误类型、耗时、第几次尝试。

`message_store.py` 用业务指纹 `msg_uid` + 唯一索引做聊天入库的幂等去重：同一文件重复导入、或不同文件有重叠消息，都不会产生重复行。

`agent.py` 用 `SqliteSaver` 持久化执行状态；`demo_recovery.py` 演示了从失败前一步回放，已成功步骤不重跑。

`task_engine.py` 用 `tasks.sqlite` 持久化槽位 / DAG / 待确认操作；写操作确认前绝不落库，重复确认幂等。

## 测试报告（Allure）

测试结果会写入 `allure-results/`（`pytest.ini` 已配置 `--alluredir`），可以生成可交互的 HTML 报告：

```bash
pip install -r requirements-dev.txt
pytest
npx --yes allure-commandline@2.46.2 serve allure-results
```

也可以先导出静态报告：

```bash
npx --yes allure-commandline@2.46.2 generate allure-results -o allure-report --clean
npx --yes allure-commandline@2.46.2 open allure-report
```

- 测试按 `epic → feature → story` 分类：个人数据 Agent → 任务引擎 / HTTP API / 可靠性 / 长期记忆 / 核心查询 / 聊天入库 / 数据入库；报告里用 **Behaviors** 视图浏览。
- 分享给他人：加 `--single-file` 生成单文件报告，只发 `allure-report-single/index.html`，对方双击即可打开，不需要安装 Allure。
  ```bash
  npx --yes allure-commandline@2.46.2 generate allure-results -o allure-report-single --clean --single-file
  ```
- `allure-results/`、`allure-report/` 已在 `.gitignore`，不会入库。
- CI 在 push / PR 时上传两个目录作为 artifact；测试失败也会上传（`if: always()`）。
- Allure 报告记录用例状态、耗时、失败 traceback 和捕获的日志；`logs/audit.jsonl` 是运行时工具调用审计，两者用途不同。

## 项目结构

```
agent.py                 # LangChain function calling + CLI（懒加载）
core.py                  # 共享查询逻辑（单一真相源）
memory_store.py          # 长期记忆 SQLite + 注入系统提示的 Middleware
task_engine.py           # 槽位 + DAG + 写操作确认 + 提醒存储
service.py               # FastAPI：聊天 / 任务 / 记忆 / 提醒 / 静态 Web
web/index.html           # 零构建 Web Demo（任务 DAG、确认按钮、记忆面板）
demo_tasks.py            # 离线演示：槽位 → DAG → 确认 → 落库（不需要 LLM）
mcp_server.py            # MCP Server 薄壳
kb.py                    # Embedding 封装 + 路径配置
resilience.py            # 错误分类 / 重试 / 缓存 / 审计
message_store.py         # 聊天入库幂等去重
ingest*.py               # 数据入库
enrich.py                # LLM 补描述
build_*_index.py         # FAISS 索引构建
sync.py                  # 增量同步
evaluate.py              # 检索层评测
eval_agent.py            # Agent 层评测
scripts/seed_demo.py     # 示例数据
tests/                   # pytest（核心查询 / 健壮性 / 任务 / 记忆 / API）
Dockerfile               # python:3.12-slim 镜像 + healthcheck
docker-compose.yml       # 默认 demo 数据 + 命名卷 pa-data 持久化
docker/entrypoint.sh     # 可选 seed + 启动 uvicorn
docs/代码导读与面试问答.md  # 必读代码地图 + 三个故事 + 20 个面试问答
DEMO分析.md              # 四个失败恢复 demo 的逐段分析
```

## 局限

- **数据规模**：个人数据（约 113 首歌 + 私人聊天），没有生产流量、并发和多租户。
- **写操作范围**：目前只有“建提醒”“记偏好”两类写操作；没有任意 CRUD、回滚、外部系统幂等键。确认粒度是整步，不支持“改参数后再执行”。
- **任务解析是规则式**：覆盖常见中文时间说法（明天 / 周五 / N 天后 / 每天 / 每周），解析不了会反问；复杂表达需要用户说清楚，或后续引入 LLM 结构化抽取。时间按服务进程本地时区解析，跨时区部署要统一 `TZ`。
- **单进程 demo**：FastAPI 普通对话用一把全局锁串行化 Agent，任务操作也用一把锁串行；多 worker 部署需要连接池 / 队列 / 分布式锁 / 鉴权。
- **Web 无流式**：请求同步返回；长回答时界面只显示“处理中”。SSE / WebSocket 是下一步。
- **长期记忆很简单**：key-value 覆盖，没有冲突仲裁、置信度、过期或敏感信息过滤。
- **评测样本小**：15 条 Agent 评测，已全量重跑但样本量只够当回归报警器；未接入 CI 回归阈值。
- **语义描述是推断**：歌曲风格 / 情绪由 LLM 根据歌名和歌手生成，冷门歌可能不准。

## 面试准备

不想在几千行里乱翻，可以按 [代码导读与面试问答](docs/代码导读与面试问答.md) 走：约 400 行必读地图、三个主链路故事、20 个追问、四天学习计划和动手练习。

## Roadmap

- [x] 结构化 + 语义混合检索
- [x] 9 个窄工具 + function calling / MCP 双协议
- [x] 错误分类 / 重试 / 缓存 / 审计
- [x] checkpoint 持久化 + 失败回放
- [x] 检索层 + Agent 层分层评测
- [x] pytest + GitHub Actions
- [x] FastAPI 服务 + Docker
- [x] 多轮任务状态（槽位 + DAG）与写操作确认
- [x] Web demo
- [x] 长期记忆（用户偏好）
- [ ] 评测接入 CI 阈值（新增工具后全量重跑已完成）
- [ ] SSE 流式输出 / 多用户鉴权
- [ ] 更多写工具：幂等键、回滚、参数修改后重新确认

## 技术栈

- **LangGraph / LangChain** — Agent 编排、工具封装、checkpoint、Middleware
- **DeepSeek** — 对话生成、风格 / 情绪描述、query expansion
- **SiliconFlow BGE-large-zh** — Embedding
- **FAISS** — 向量检索（COSINE）
- **SQLite** — 结构化存储、任务状态、长期记忆、聊天入库、审计
- **FastAPI / Uvicorn** — HTTP API 与 Web Demo
- **Docker / Compose** — 一键运行
- **MCP** — 跨宿主工具协议

## License

MIT
