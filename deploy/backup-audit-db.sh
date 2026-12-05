#!/usr/bin/env bash
# 每天备份 audit.db：本机留 N 天，并（可选）用 lark-cli 传一份到飞书云盘文件夹（云盘上的旧文件不会自动删）。
# 用 SQLite 的在线备份接口，机器人正在写库也能拷出完整、一致的文件（不要直接 cp）。
#
# 环境变量（都可选）：
#   APP_DIR            机器人目录，默认 ~/dms-staff-ops-bot
#   AUDIT_DB_PATH      库文件，默认 $APP_DIR/audit.db
#   BACKUP_DIR         本机备份目录，默认 ~/audit-backups
#   KEEP_DAYS          本机保留天数，默认 14
#   DRIVE_FOLDER_TOKEN 飞书云盘文件夹 token；不设就只做本机备份
#   DRIVE_AS           上传身份 bot|user，默认 bot
set -euo pipefail
umask 077

APP_DIR="${APP_DIR:-$HOME/dms-staff-ops-bot}"
DB="${AUDIT_DB_PATH:-$APP_DIR/audit.db}"
DEST="${BACKUP_DIR:-$HOME/audit-backups}"
KEEP="${KEEP_DAYS:-14}"
AS="${DRIVE_AS:-bot}"
PY="${PYTHON:-$APP_DIR/venv/bin/python}"
[ -x "$PY" ] || PY=python3

[ -f "$DB" ] || { echo "找不到库文件：$DB" >&2; exit 1; }
mkdir -p "$DEST"
chmod 700 "$DEST"

NAME="audit-$(date +%Y%m%d-%H%M%S).db"
OUT="$DEST/$NAME"

"$PY" - "$DB" "$OUT" <<'EOF'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
dst.close(); src.close()
if ok != "ok":
    sys.exit(f"备份文件校验失败：{ok}")
EOF
gzip -f "$OUT"
OUT="$OUT.gz"
NAME="$NAME.gz"
echo "本机备份：$OUT ($(du -h "$OUT" | cut -f1))"

find "$DEST" -name 'audit-*.db.gz' -mtime +"$KEEP" -delete

if [ -n "${DRIVE_FOLDER_TOKEN:-}" ]; then
  lark-cli drive +upload --as "$AS" --file "$OUT" --name "$NAME" \
    --folder-token "$DRIVE_FOLDER_TOKEN" >/dev/null
  echo "已上传飞书云盘：$NAME"
else
  echo "未设置 DRIVE_FOLDER_TOKEN，只做了本机备份"
fi
