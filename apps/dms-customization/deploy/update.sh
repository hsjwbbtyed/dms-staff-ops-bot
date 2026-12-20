#!/usr/bin/env bash
# 在线更新：拉最新代码 → 更新依赖 → 重启 → 健康检查。失败会自动回到更新前的版本。
#   sudo bash /opt/ops-console/apps/dms-customization/deploy/update.sh            # 更新到分支最新
#   sudo bash /opt/ops-console/apps/dms-customization/deploy/update.sh <提交号>    # 回到某个版本（回滚）
set -euo pipefail
APP="${APP:-/opt/ops-console}"; OPS_USER="${OPS_USER:-opsconsole}"; PORT="${PORT:-8000}"; TARGET="${1:-}"
as_ops() { runuser -u "$OPS_USER" -- "$@"; }
restart() { if [ -d /run/systemd/system ]; then systemctl restart ops-console; else echo "（没有 systemd：请手动重启服务）"; fi; }
cd "$APP"
BRANCH="$(cat .git/deploy-branch 2>/dev/null || git rev-parse --abbrev-ref HEAD)"
OLD=$(git rev-parse HEAD)
as_ops git fetch -q origin
if [ -n "$TARGET" ]; then as_ops git checkout -q "$TARGET"                                            # 回滚 / 指定版本（会停在「游离」状态，下次不带参数更新就回到分支最新）
else as_ops git checkout -q "$BRANCH" && as_ops git merge --ff-only -q "origin/$BRANCH"; fi          # 只快进：本地有改动或分支分叉会直接报错，不会覆盖
NEW=$(git rev-parse HEAD)
[ "$OLD" = "$NEW" ] && echo "已经是最新（${NEW:0:8}）" || echo "更新：${OLD:0:8} → ${NEW:0:8}"
as_ops "$APP/.venv/bin/pip" install -q -r apps/dms-customization/requirements-server.txt
restart
[ -d /run/systemd/system ] || exit 0
for i in 1 2 3 4 5 6 7 8; do sleep 1; curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && { echo "OK：服务已重启，当前版本 ${NEW:0:8}"; exit 0; }; done
echo "健康检查没通过，回到更新前的版本 ${OLD:0:8}"; as_ops git checkout -q "$OLD"; restart; journalctl -u ops-console -n 20 --no-pager; exit 1
