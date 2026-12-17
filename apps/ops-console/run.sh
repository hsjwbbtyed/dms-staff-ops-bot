#!/usr/bin/env bash
# 演示数据：apps/ops-console/run.sh
# 真实 DMS：ADAPTER=dms DMS_TOKEN=... DMS_AUTH_TAG=... apps/ops-console/run.sh
# 只监听本机（127.0.0.1）：控制台还没有登录/权限，不要暴露到网络上。
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
cd "$ROOT"
export PYTHONPATH="$ROOT:$HERE${PYTHONPATH:+:$PYTHONPATH}"   # 根目录：复用机器人的 app.core.*
exec python3 -m uvicorn ops_console.main:app --host 127.0.0.1 --port "${PORT:-8000}"
