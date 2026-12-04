#!/bin/sh
# 容器入口：可选写入 demo 数据，然后启动 FastAPI。
set -eu

# 确保数据目录存在（volumes 挂载时宿主机目录可能为空）
for path in "${KB_DB_PATH:-}" "${TASK_DB_PATH:-}" "${MEMORY_DB_PATH:-}" "${CHECKPOINT_DB_PATH:-}"; do
  if [ -n "$path" ]; then
    mkdir -p "$(dirname "$path")"
  fi
done

# 默认写入示例数据；接入真实数据时设置 SEED_DEMO=0
if [ "${SEED_DEMO:-0}" = "1" ]; then
  echo "[entrypoint] seeding demo data into ${KB_DB_PATH:-/app/data/demo.db}"
  python scripts/seed_demo.py --db "${KB_DB_PATH:-/app/data/demo.db}"
fi

exec uvicorn service:app --host 0.0.0.0 --port "${PORT:-8000}"
