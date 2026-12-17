#!/usr/bin/env bash
# 一条命令跑起来看效果（后端顺带托管打包好的前端）：apps/learning-center/run.sh → http://127.0.0.1:8001
# 前后端分开开发：后端 `cd backend && uvicorn lc.main:app --port 8001 --reload`，前端 `cd frontend && npm run dev`（5173）
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
[ -d "$HERE/backend/media/video" ] || python3 "$HERE/tools/make_demo_media.py"
if [ ! -f "$HERE/frontend/dist/index.html" ]; then (cd "$HERE/frontend" && npm ci --no-audit --no-fund && npm run build); fi
cd "$HERE/backend"
LC_FRONTEND_DIST="$HERE/frontend/dist" exec python3 -m uvicorn lc.main:app --host 127.0.0.1 --port "${PORT:-8001}"
