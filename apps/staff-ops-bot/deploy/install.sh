#!/bin/bash
# One-time install on the company server (Linux, python3.10+). Run as root from apps/staff-ops-bot of the monorepo checkout:  sudo bash deploy/install.sh
set -euo pipefail
APP=/opt/dms-staff-ops-bot; CONF=/etc/dms-staff-ops-bot
id dmsbot >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin dmsbot
mkdir -p "$APP" "$CONF"; cp -r app main.py requirements.txt "$APP"/; cp -r ../../packages/dms_core/dms_core "$APP"/   # shared DMS layer (packages/dms_core)
python3 -m venv "$APP/.venv"; "$APP/.venv/bin/pip" install -q -r requirements.txt
[ -f "$CONF/bot.env" ] || { cp deploy/bot.env.example "$CONF/bot.env"; echo ">> fill in $CONF/bot.env (secrets), then start the service"; }
chown -R dmsbot: "$APP"; chmod 700 "$CONF"; chmod 600 "$CONF/bot.env"; chown -R dmsbot: "$CONF"
cp deploy/dms-staff-ops-bot.service /etc/systemd/system/; systemctl daemon-reload
echo "start:  systemctl enable --now dms-staff-ops-bot     logs: journalctl -u dms-staff-ops-bot -f"
