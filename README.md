# 个人知识库 Agent（Personal Knowledge Base Agent）

把我的个人数据（听歌记录、聊天记录…）接进来，做成一个能回答「我最近在听什么 / 我听过很丧的歌吗」这类问题的检索式问答 Agent。

**核心思路：结构化 + 非结构化混合。** 精确问题（我最常听谁、某首歌放了几次）走 SQL；模糊问题（很丧 / 治愈 / 适合什么场景）走向量语义检索。Agent 自己判断走哪条，不用调用方操心。

## 架构

```
数据源（网易云 / QQ / …）
   │ fetch/ 采集
   ▼
原始数据 record.json
   │ ingest.py 清洗入库
   ▼
SQLite  kb.db（结构化：歌名/歌手/播放次数）
   │                       │
   │ enrich.py（LLM 补风格/情绪描述）│
   ▼                       ▼
query_songs             search_songs
(SQL 精确查)             (FAISS 向量语义查)
   └──────────┬──────────┘
              ▼
     LangGraph Agent 自动路由
```

## 快速开始

```bash
# 1. 装依赖
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt

# 2. 配密钥
cp .env.example .env            # 然后填入真实密钥

# 3. 跑流水线（都在项目根目录运行）
cd fetch && node --env-file=../.env fetch_record.js && cd ..   # 采集听歌记录 → record.json
python ingest.py                # 入库 → kb.db
python enrich.py                # LLM 生成风格/情绪描述
python build_index.py           # 描述向量化 → song_index/
python agent.py                 # 双工具 Agent 问答
```

## 数据流水线

| 脚本 | 作用 | 输入 | 输出 |
|---|---|---|---|
| `fetch/fetch_record.js` | 采集网易云听歌记录 | 网易云 API（cookie） | `fetch/record.json` |
| `ingest.py` | 听歌记录清洗入库 | `fetch/record.json` | `kb.db`（SQLite） |
| `ingest_qq.py` | QQ 聊天记录解析入库（inbox 半自动） | `inbox/*.txt` | `messages` 表 |
| `enrich.py` | LLM 生成风格/情绪描述 | `kb.db` | `description` 列 |
| `build_index.py` | 描述向量化 | `kb.db` | `song_index/`（FAISS） |
| `agent.py` | 多工具检索 Agent | `kb.db` + `song_index/` | 回答问题 |
| `sync.py` | 增量同步（只更新变化部分） | 网易云 API + 旧库 | 新歌入库/描述/索引 + 报告 |
| `evaluate.py` | 检索质量评测 | `eval_set.json` | Recall@5 / MRR |

## 三个工具的分工

| 工具 | 底层 | 适合的问题 | 例子 |
|---|---|---|---|
| `query_songs` | SQLite / SQL | 听歌精确查询 | 我最常听谁、听过鹿晗吗、某歌放了几次 |
| `search_songs` | FAISS / 余弦相似度 | 听歌模糊语义 | 我听过很丧的歌吗、有没有治愈的歌 |
| `query_chat` | SQLite / SQL | 聊天精确查询 | 我和张三聊了什么、谁某天说了什么 |

## 技术栈

- **LangGraph** — Agent 编排 + 工具自动路由
- **DeepSeek** — 对话生成 + 风格/情绪描述生成
- **SiliconFlow BGE-large-zh** — 文本向量化（Embedding）
- **FAISS** — 向量库（余弦相似度）
- **SQLite** — 结构化存储
- **NeteaseCloudMusicApi** — 网易云数据采集（封装 weapi 加密）

## 评测

`eval_set.json` 是评测集（11 条语义查询 + gold 关键词），`evaluate.py` 跑检索并算指标。

当前语义检索质量（BGE-large-zh，余弦相似度）：

| 指标 | 值 | 含义 |
|---|---|---|
| MRR | 0.768 | 7/11 条查询 top-1 就是相关歌 |
| Recall@5 | 0.335 | top-5 平均捞回 1/3 的 gold（部分受大 gold 天花板限制） |

已知弱点：「燃/热血」「运动/动感」「治愈」等情绪词命中率偏低，因为 LLM 生成的描述里这类词少；具体流派（民谣/摇滚/雨天/古典）检索很稳。评测的诚实局限：gold 按描述关键词取，与描述同源，不是完全独立的人工标注。

## 当前状态

- ✅ 网易云线：113 首歌，SQL + 语义双检索，Agent 自动路由
- ✅ QQ 聊天线：inbox 半自动模式入库 + query_chat 查询
- ✅ 检索质量评测：eval_set.json + evaluate.py（MRR 0.768 / Recall@5 0.335）
- ✅ 增量同步：sync.py 采集→差集→覆盖更新+增量处理，真实检测到新歌
- ⏳ 数据源扩展（微信 / 腾讯视频 / 抖音，复用 inbox 模式）

## 局限

- 语义检索的描述由 LLM 推断生成，对冷门歌可能不准，后续可用歌词替换增强。
- 网易云 `MUSIC_U` cookie 是登录态凭证，约 2027-05 过期，需定期更新。
