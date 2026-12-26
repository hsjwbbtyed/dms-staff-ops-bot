#!/usr/bin/env bash
# 一键部署 / 更新 DMS 二次开发页面（无需 sudo）。可重复运行：再跑一次 = 更新到最新并重启。
#   bash ~/dms-src/apps/dms-customization/deploy/deploy-user.sh
# 默认监听 0.0.0.0（同一网络里拿到「带密钥的链接」的人都能用）；只想自己用：CONSOLE_HOST=127.0.0.1 再运行。
set -uo pipefail
SRC="$HOME/dms-src"; VENV="$HOME/dms-venv"; CONF="$HOME/.config/ops-console"; BOT_ENV="${BOT_ENV:-$HOME/dms-staff-ops-bot/.env}"
BRANCH="${BRANCH:-merge-staff-ops}"
main() {
mask() { sed -E 's/(eyJ[A-Za-z0-9._-]{10,}|[A-Za-z0-9+\/._=-]{32,})/***/g'; }
die() { echo "❌ $*"; exit 1; }
step() { echo; echo "▶ $*"; }

step "1/5 更新代码（$BRANCH）"
[ -d "$SRC/.git" ] || die "没有 $SRC，请先 git clone 到这里"
cd "$SRC" || die "进不了 $SRC"
git fetch -q origin "$BRANCH" || die "git fetch 失败（部署密钥？）"
git checkout -q "$BRANCH" 2>/dev/null || git checkout -q -b "$BRANCH" "origin/$BRANCH" || die "切不到分支 $BRANCH"
git merge --ff-only -q "origin/$BRANCH" || die "不能快进更新（本地有改动？）：$(git status -s | head -3)"
echo "当前版本 $(git rev-parse --short HEAD)"
[ -d apps/dms-customization ] || die "代码里没有 apps/dms-customization，分支不对？"

step "2/5 Python 环境"
if [ ! -x "$VENV/bin/python" ]; then python3 -m venv "$VENV" || die "建不了虚拟环境（可能缺 python3-venv，需要管理员装）"; fi
"$VENV/bin/pip" install -q -r apps/dms-customization/requirements-server.txt 2>&1 | tail -3
"$VENV/bin/python" -c "import fastapi, uvicorn, httpx" || die "依赖没装好"

# 机器人用「令牌插件」自动登录续期时，运营台的虚拟环境里也要有这个插件（同一份，别另装别的版本）
if grep -qs '^DMS_TOKEN_PLUGIN_CONFIG=' "$CONF/console.env" "$BOT_ENV" && ! "$VENV/bin/python" -c "import dms_token_plugin" 2>/dev/null; then
  WHL=$(ls -t "$HOME"/dms-yg-token-plugin-*/*.whl "$HOME"/dms-yg-token-plugin-*/dist/*.whl 2>/dev/null | head -1)
  if [ -n "$WHL" ]; then
    "$VENV/bin/pip" install -q "$WHL" 2>&1 | tail -3
  else
    PKG=$(ls -d "$HOME"/dms-staff-ops-bot/venv/lib/python*/site-packages/dms_token_plugin "$HOME"/dms-staff-ops-bot/.venv/lib/python*/site-packages/dms_token_plugin 2>/dev/null | head -1)
    if [ -n "$PKG" ]; then
      mkdir -p "$CONF/plugin-link"; ln -sfn "$PKG" "$CONF/plugin-link/dms_token_plugin"
      echo "$CONF/plugin-link" > "$("$VENV/bin/python" -c 'import site;print(site.getsitepackages()[0])')/dms-plugin-link.pth"
    fi
  fi
  "$VENV/bin/python" -c "import dms_token_plugin" 2>&1 | tail -2
  "$VENV/bin/python" -c "import dms_token_plugin" 2>/dev/null || die "令牌插件装不上：把上面这几行报错发给我（里面没有密钥）"
  echo "令牌插件已装好"
fi

step "3/5 配置（DMS 凭证从机器人的 .env 复制，不显示内容）"
mkdir -p "$CONF"; chmod 700 "$CONF"
if [ ! -f "$CONF/console.env" ]; then
  [ -f "$BOT_ENV" ] || die "找不到机器人的配置 $BOT_ENV（用 BOT_ENV=路径 再运行）"
  : > "$CONF/console.env"; chmod 600 "$CONF/console.env"
  grep -E '^DMS_' "$BOT_ENV" >> "$CONF/console.env" || true
  echo "ADAPTER=dms" >> "$CONF/console.env"
  for k in DMS_TOKEN_PLUGIN_CONFIG DMS_TOKEN_PLUGIN_TARGET; do
    v=$(grep "^$k=" "$CONF/console.env" | head -1 | cut -d= -f2- | sed -e 's/^["'"'"']//' -e 's/["'"'"']$//')
    case "$v" in ""|/*) ;; *) sed -i "s#^$k=.*#$k=$(cd "$(dirname "$BOT_ENV")" && cd "$(dirname "$v")" 2>/dev/null && pwd)/$(basename "$v")#" "$CONF/console.env";; esac
  done
fi
chmod 600 "$CONF/console.env"
if ! grep -q '^CONSOLE_ACCESS_KEY=' "$CONF/console.env"; then echo "CONSOLE_ACCESS_KEY=$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')" >> "$CONF/console.env"; fi
N=$(grep -c '^DMS_' "$CONF/console.env"); echo "已有 $N 个 DMS_ 变量"
[ "$N" -ge 1 ] || die "console.env 里没有 DMS_ 变量，请检查 $BOT_ENV"

step "4/5 启动脚本"
cat > "$HOME/start-dms-console.sh" <<'EOS'
#!/usr/bin/env bash
set -e
cd ~/dms-src/apps/dms-customization
# 逐行读 KEY=VALUE，不当 shell 脚本执行：等号后有空格、密码里有 $ & ; 空格 都没问题，引号可有可无
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in ''|\#*) continue;; esac
  case "$line" in *=*) ;; *) continue;; esac
  k="${line%%=*}"; v="${line#*=}"; k="$(printf '%s' "$k" | tr -d ' \t')"
  v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
  case "$v" in
    \"*) v="${v#\"}"; v="${v%%\"*}";;                                   # "带引号的值"（引号后面的注释丢掉）
    \'*) v="${v#\'}"; v="${v%%\'*}";;
    *) v="$(printf '%s' "$v" | sed -E 's/[[:space:]]+#.*$//')";;         # 行尾「  # 注释」去掉，和机器人读 .env 的规则一致
  esac
  case "$k" in ''|*[!A-Za-z0-9_]*) continue;; esac
  export "$k=$v"
done < ~/.config/ops-console/console.env
export PYTHONPATH=~/dms-src/packages/dms_core:$PWD
export CONSOLE_AUDIT_DB=~/.config/ops-console/audit.db
exec ~/dms-venv/bin/python -m uvicorn ops_console.main:app --host "${CONSOLE_HOST:-0.0.0.0}" --port "${PORT:-8000}" --proxy-headers
EOS
chmod +x "$HOME/start-dms-console.sh"
printf '#!/usr/bin/env bash\ncd ~/dms-src && git pull --ff-only && bash apps/dms-customization/deploy/deploy-user.sh\n' > "$HOME/update-dms-console.sh"; chmod +x "$HOME/update-dms-console.sh"   # 以后更新只需：bash ~/update-dms-console.sh

step "5/5 （重新）启动并检查"
if [ -f "$HOME/dms-console.pid" ] && kill -0 "$(cat "$HOME/dms-console.pid")" 2>/dev/null; then
  kill "$(cat "$HOME/dms-console.pid")"; sleep 1
fi
PORT=""
for p in 8000 8001 8002 8003 8010 8020; do
  (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null || { PORT=$p; break; }
done
[ -n "$PORT" ] || die "8000-8020 端口都被占用"
PORT=$PORT nohup "$HOME/start-dms-console.sh" > "$HOME/dms-console.log" 2>&1 &
echo $! > "$HOME/dms-console.pid"
for i in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if out=$(curl -fsS "http://127.0.0.1:$PORT/api/health" 2>/dev/null); then
    echo "✅ 服务已启动：$out （端口 $PORT，版本 $(git -C "$SRC" rev-parse --short HEAD)）"
    echo
    KEY=$(grep '^CONSOLE_ACCESS_KEY=' "$CONF/console.env" | cut -d= -f2-)
    IP=$(hostname -I 2>/dev/null | awk '{print $1}')
    PUB=$(grep '^CONSOLE_PUBLIC_URL=' "$CONF/console.env" | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's#/*$##')
    if [ -n "$PUB" ]; then
      echo "发给同事的链接（没有账号登录，谁拿到这个链接谁就能用，也就能批量关单）："
      echo "  $PUB/?key=$KEY"
      echo "链接泄露了：删掉 console.env 里的 CONSOLE_ACCESS_KEY 那行，再运行本脚本换一个。"
      exit 0
    fi
    echo "发给同事的链接（没有账号登录，谁拿到这个链接谁就能用，也就能批量关单）："
    echo "  http://$IP:$PORT/?key=$KEY"
    echo "打不开多半是服务器防火墙没放行 $PORT 端口，需要管理员开。链接泄露了：删掉 console.env 里的 CONSOLE_ACCESS_KEY 那行，再运行本脚本换一个。"
    exit 0
  fi
done
echo "❌ 健康检查没通过，最后 30 行日志（已打码）："; tail -30 "$HOME/dms-console.log" | mask; exit 1
}
main "$@"
exit $?
