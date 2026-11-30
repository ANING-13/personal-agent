# Personal Data Agent

多源个人数据（听歌 / 聊天）的检索与工具编排 Agent：**精确问题走 SQL，模糊问题走向量**；同一套查询逻辑同时暴露为 LangChain function calling 和 MCP Server。

这不是一个“调 API + 聊天界面”的 demo。项目重点是四件事：**混合检索、窄工具设计、失败处理与状态恢复、可量化评测**。

## 项目定位

- **数据源**：网易云听歌记录、QQ 聊天记录（可扩展到微信 / 其他 IM）。
- **查询方式**：结构化字段（播放次数、歌手、聊天对象）走 SQLite；风格 / 情绪 / 话题走 FAISS 语义检索。
- **接入方式**：命令行 Agent + MCP Server；Claude Desktop、Cursor 等任意 MCP 宿主都能调用同一套工具。
- **工程重点**：工具调用错误分类与重试、幂等缓存、审计日志、checkpoint 持久化、失败回放、分层评测。

## 核心设计

| 决策 | 做法 | 为什么 |
|---|---|---|
| 窄工具，不让模型写 SQL | 8 个单意图工具，模型只填 `singer` / `name` / `limit` 等参数 | 语义口径锁死、`?` 参数化防注入、路由更稳、可单测 |
| 混合检索 | 精确字段走 SQLite，模糊语义走 FAISS + BGE | 两种查询模式各用各的长处，不用向量硬扛精确条件 |
| Query expansion | 检索前用 LLM 把场景话改写成关键词密集的查询 | 修复 query-document 词汇鸿沟（“适合运动” vs “健身/燃/节奏感”） |
| 单一真相源 | `core.py` 放真实查询逻辑，`agent.py` / `mcp_server.py` 只做协议薄壳 | 修一次 bug 两处生效；业务层与协议层解耦 |
| 错误先分类 | `resilience.py` 区分暂时性 / 确定性错误 | 暂时性才重试；确定性立即失败；未知错误按确定性处理 |
| Checkpoint + 回放 | LangGraph `SqliteSaver` 每步落盘；按 `checkpoint_id` 从失败前一步继续 | 进程重启可续聊；失败只重跑失败步骤，已成功步骤不重跑 |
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
    G --> L[SqliteSaver<br/>checkpoint]
```

## 工具

| 工具 | 类型 | 用途 |
|---|---|---|
| `most_played` | SQL | 累计播放 Top N |
| `recent_played` | SQL | 近一周播放 Top N |
| `songs_by_singer` | SQL | 某歌手的歌及播放次数 |
| `song_stats` | SQL | 某首歌的播放次数 / 排名 |
| `search_songs` | 向量 | 按风格 / 情绪检索听歌记录 |
| `chat_with` | SQL | 和某个聊天对象的最近消息 |
| `search_messages` | SQL | 按精确关键词搜聊天记录 |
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

脚本会生成 `demo.db`，包含 12 首虚构歌曲和 16 条虚构聊天，足以演示 SQL 查询、语义检索和 MCP 工具列表。

### 3. 构建语义索引（可选）

没有 `SILICONFLOW_API_KEY` 时，SQL 查询仍然可用；语义检索工具会返回明确的错误信息。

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

### 4. 运行 Agent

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

Agent 层（`eval_agent.py`，15 条）：

| 指标 | 值 |
|---|---|
| 工具调用准确率 | 15/15 |
| 参数准确率 | 15/15 |
| 任务成功率 | 14/15 |

**评测的诚实局限**：

- 检索集的 gold 按描述关键词取，与描述同源，不是完全独立的人工标注。
- 15 条 Agent 评测样本量偏小，适合发现明显回归，不足以做统计显著性结论。
- 模糊题用 LLM 当裁判，参考答案写“判定标准”而不是“具体答案”，避免假阴性。

## 可靠性

`resilience.py` 是工具调用的统一健壮性层：

- **错误分类**：暂时性（数据库锁、超时、429、408/425/500/502/503/504）可重试；确定性（鉴权、参数、表不存在、429 配额耗尽、501/505/511）立即失败；无法归类按确定性处理。
- **退避**：指数退避 + 抖动；服务端给 `Retry-After` 时以服务端为准，超过本地上限直接快速失败。
- **缓存**：只读工具同参数 N 秒内复用；缓存不等于幂等，写操作仍需幂等键。
- **审计**：`logs/audit.jsonl` 记录工具名、状态、错误类型、耗时、第几次尝试。

`message_store.py` 用业务指纹 `msg_uid` + 唯一索引做聊天入库的幂等去重：同一文件重复导入、或不同文件有重叠消息，都不会产生重复行。

`agent.py` 用 `SqliteSaver` 持久化执行状态；`demo_recovery.py` 演示了从失败前一步回放，已成功步骤不重跑。

## 项目结构

```
core.py                  # 共享查询逻辑（单一真相源）
agent.py                 # LangChain function calling 薄壳 + CLI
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
tests/                   # pytest
面试复盘.md               # 设计取舍、踩坑与复盘
```

## 局限

- **数据规模**：个人数据（约 113 首歌 + 私人聊天），没有生产流量、并发和多租户。
- **工具只读**：当前 8 个工具全是查询，没有写操作；写操作的幂等键、人工确认、回滚还没落地。
- **任务偏单跳**：平均步数 1.00，多步能力只有 2 步工具链 demo。
- **未服务化**：目前是 CLI + stdio MCP，没有 HTTP API、容器化和指标监控。
- **评测样本小**：15 条 Agent 评测，尚未接入 CI 回归阈值。
- **语义描述是推断**：歌曲风格 / 情绪由 LLM 根据歌名和歌手生成，冷门歌可能不准。

## Roadmap

- [x] 结构化 + 语义混合检索
- [x] 8 个窄工具 + function calling / MCP 双协议
- [x] 错误分类 / 重试 / 缓存 / 审计
- [x] checkpoint 持久化 + 失败回放
- [x] 检索层 + Agent 层分层评测
- [x] pytest + GitHub Actions
- [ ] FastAPI 服务 + Docker
- [ ] 多轮任务状态（槽位 + DAG）与写操作确认
- [ ] Web demo
- [ ] 长期记忆（用户偏好）

## 技术栈

- **LangGraph / LangChain** — Agent 编排、工具封装、checkpoint
- **DeepSeek** — 对话生成、风格 / 情绪描述、query expansion
- **SiliconFlow BGE-large-zh** — Embedding
- **FAISS** — 向量检索（COSINE）
- **SQLite** — 结构化存储、聊天入库、审计
- **MCP** — 跨宿主工具协议

## License

MIT
