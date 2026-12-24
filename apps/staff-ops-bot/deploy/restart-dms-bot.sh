#!/bin/bash
# Restart the staff-ops bot (no sudo) AFTER the code was pulled. Called by ~/update-dms-bot.sh; "--force" restarts even when the bot
# is in the middle of a job. The bot writes ~/dms-staff-ops-bot/.bot-busy: one line per card job it is running right now.
cd ~/dms-staff-ops-bot || exit 1
BUSY=.bot-busy
if [ "$1" != "--force" ] && [ -s "$BUSY" ]; then
  echo "⚠️ 代码已更新，但机器人正在执行下面的操作，所以没有重启（重启会打断它）："
  sed 's/^/   · /' "$BUSY"
  echo "等它做完（一般几十秒）再运行 ~/update-dms-bot.sh；一定要现在重启就加 --force："
  echo "   ~/update-dms-bot.sh --force"
  exit 2
fi
pkill -KILL -f "venv/bin/python main.py"
sleep 1
~/dms-bot-keepalive.sh
echo "机器人进程数：$(pgrep -fc 'venv/bin/python main.py')（应为 1）  版本：$(git rev-parse --short HEAD)"
