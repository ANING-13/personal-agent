# -*- mode: dockerfile -*-
# 个人数据 Agent：FastAPI + Web Demo。
# 默认使用 demo 数据；真实数据通过 volumes 挂载到 /app/data，并关闭 SEED_DEMO。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    KB_DB_PATH=/app/data/demo.db \
    KB_SONG_INDEX_PATH=/app/data/demo_song_index \
    KB_CHAT_INDEX_PATH=/app/data/demo_chat_index \
    CHECKPOINT_DB_PATH=/app/data/checkpoints.sqlite \
    TASK_DB_PATH=/app/data/tasks.sqlite \
    MEMORY_DB_PATH=/app/data/memory.sqlite \
    SEED_DEMO=1

# faiss-cpu 依赖 libgomp；slim 镜像默认没有
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN useradd --create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

ENTRYPOINT ["sh", "docker/entrypoint.sh"]
