# -*- coding: utf-8 -*-
"""
共享基础设施：Embedding 封装 + FAISS 向量库加载。

agent.py / build_index.py / evaluate.py 共用，避免三处复制同一套 SiliconFlowEmbeddings。
"""
import os
import numpy as np
from dotenv import load_dotenv
from openai import OpenAI
from langchain_core.embeddings import Embeddings
from langchain_community.vectorstores import FAISS

# 按 kb.py 所在目录加载 .env，不依赖运行时 cwd ——
# MCP 宿主（Claude Desktop / Cursor）启动 server 时 cwd 不定，相对路径会找不到配置。
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(_BASE_DIR, ".env"))

QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："


def _resolve_path(env_name: str, default_name: str) -> str:
    """环境变量可覆盖数据/索引路径；相对路径按项目根目录解析，避免依赖 cwd。"""
    value = os.environ.get(env_name)
    if not value:
        return os.path.join(_BASE_DIR, default_name)
    return value if os.path.isabs(value) else os.path.join(_BASE_DIR, value)


DB_PATH = _resolve_path("KB_DB_PATH", "kb.db")
INDEX_PATH = _resolve_path("KB_SONG_INDEX_PATH", "song_index")
CHAT_INDEX_PATH = _resolve_path("KB_CHAT_INDEX_PATH", "chat_index")
EMBED_BATCH = 32   # 一次 embedding 请求的最大条数（避免超过 API 批量上限）
EMBEDDING_MODEL = "BAAI/bge-large-zh-v1.5"
EMBEDDING_BASE_URL = "https://api.siliconflow.cn/v1"


def _unit(vec):
    """L2 归一化（BGE 官方要求，让余弦相似度=内积）。"""
    v = np.array(vec, dtype=np.float32)
    return (v / np.linalg.norm(v)).tolist()


class SiliconFlowEmbeddings(Embeddings):
    def __init__(self, api_key, model=EMBEDDING_MODEL, base_url=EMBEDDING_BASE_URL,
                 max_retries=2):
        super().__init__()
        # 默认保留 SDK 自带重试（build_index / evaluate 等独立脚本用）；
        # 运行时查询（core.py）传 0，把重试统一交给 resilience 层，避免两层叠加放大。
        self.client = OpenAI(api_key=api_key, base_url=base_url, max_retries=max_retries)
        self.model = model

    def embed_documents(self, texts):
        out = []
        for i in range(0, len(texts), EMBED_BATCH):   # 分批请求，避免超 API 批量上限
            resp = self.client.embeddings.create(model=self.model, input=texts[i:i + EMBED_BATCH])
            out.extend(_unit(d.embedding) for d in resp.data)
        return out

    def embed_query(self, text):
        resp = self.client.embeddings.create(
            model=self.model, input=QUERY_INSTRUCTION + text)
        return _unit(resp.data[0].embedding)


def load_vectorstore(index_path=INDEX_PATH, max_retries=2):
    """加载 FAISS 向量库（build_index.py 生成的）。"""
    emb = SiliconFlowEmbeddings(api_key=os.environ["SILICONFLOW_API_KEY"],
                                max_retries=max_retries)
    return FAISS.load_local(index_path, emb, allow_dangerous_deserialization=True)
