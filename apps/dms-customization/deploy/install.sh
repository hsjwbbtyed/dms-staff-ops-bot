#!/usr/bin/env bash
# 第一次安装（Linux，需要 python3.10+、git；用 root 运行）：
#   sudo bash install.sh https://github.com/<你的账号>/dms-staff-ops-bot.git ops-console
# 之后更新用 update.sh。可用环境变量改路径 / 账号：APP（默认 /opt/ops-console）、CONF（/etc/ops-console）、OPS_USER（opsconsole）。
set -euo pipefail
REPO="${1:?用法: install.sh <仓库地址> [分支，默认 ops-console]}"; BRANCH="${2:-ops-console}"
APP="${APP:-/opt/ops-console}"; CONF="${CONF:-/etc/ops-console}"; OPS_USER="${OPS_USER:-opsconsole}"
id "$OPS_USER" >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin "$OPS_USER"
if [ -d "$APP/.git" ]; then echo "$APP 已经存在，请改用 update.sh"; exit 1; fi
git clone --branch "$BRANCH" "$REPO" "$APP"          # 私有仓库：用带读权限的 deploy key / token 的地址
echo "$BRANCH" > "$APP/.git/deploy-branch"            # update.sh 要回到的分支（回滚到某个版本后，再更新就回到这个分支的最新）
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/apps/dms-customization/requirements-server.txt"
mkdir -p "$CONF"
[ -f "$CONF/console.env" ] || { cp "$APP/apps/dms-customization/deploy/console.env.example" "$CONF/console.env"; echo ">> 先填好 $CONF/console.env（DMS 凭证），再启动服务"; }
chown -R "$OPS_USER": "$APP" "$CONF"; chmod 700 "$CONF"; chmod 600 "$CONF/console.env"
if [ -d /run/systemd/system ]; then
  cp "$APP/apps/dms-customization/deploy/ops-console.service" /etc/systemd/system/ && systemctl daemon-reload
  echo "下一步：1) 编辑 $CONF/console.env   2) systemctl enable --now ops-console"
else
  echo "（这台机器没有运行 systemd，已跳过服务文件；手动启动见 docs/DEPLOY.md）"
fi
echo "         3) 配 nginx（deploy/nginx-ops-console.conf）并建登录账号   4) curl http://127.0.0.1:8000/api/health"
