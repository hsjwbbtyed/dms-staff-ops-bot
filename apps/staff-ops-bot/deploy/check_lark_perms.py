#!/usr/bin/env python3
"""Read-only check of what the Lark app may do, from the bot's own credentials (.env). Sends nothing, changes nothing.

    cd ~/dms-staff-ops-bot/apps/staff-ops-bot && ../../venv/bin/python deploy/check_lark_perms.py     (or: venv/bin/python …)

When a call is refused, Lark's own answer names the permission it wants: that text is printed as it is."""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "packages", "dms_core"))

from main import _load_dotenv  # noqa: E402

_load_dotenv(os.path.join(os.getcwd(), ".env"))
from app.config import Config  # noqa: E402
from app.core.lark import Lark  # noqa: E402

cfg = Config.from_env()
lark = Lark(cfg)
rows: list[tuple[str, str, str]] = []


def record(what: str, ok: bool, detail: str = "") -> None:
    rows.append(("✅" if ok else "❌", what, detail))


def short(resp) -> str:
    return f"{getattr(resp, 'code', '')} {(getattr(resp, 'msg', '') or '')[:300]}"


# 1. the bot itself
oid = lark.bot_open_id()
record("机器人自己的信息（bot/v3/info）", bool(oid), "" if oid else "读不到：应用没有启用机器人能力？")

# 2. groups the bot is in
try:
    n = len(lark.group_chats())
    record("读取机器人所在的群（im:chat）", True, f"{n} 个群")
except Exception as e:  # noqa: BLE001
    record("读取机器人所在的群（im:chat）", False, str(e)[:300])

# 3. a person's profile: name, and the employee number
who = cfg.owner_open_id or (cfg.bot_allowed_open_ids[0] if cfg.bot_allowed_open_ids else "")
if who:
    from lark_oapi.api.contact.v3 import GetUserRequest
    try:
        resp = lark.client.contact.v3.user.get(GetUserRequest.builder().user_id(who).user_id_type("open_id").build())
    except Exception as e:  # noqa: BLE001 - e.g. the app id / secret are wrong
        resp = None
        record("读取用户资料", False, f"调用失败：{str(e)[:200]}")
    if resp is None:
        pass
    elif resp.success() and resp.data and resp.data.user:
        u = resp.data.user
        record("读取用户姓名（通讯录基本信息）", bool(getattr(u, "name", "")), f"姓名 {'读到了' if getattr(u, 'name', '') else '是空的'}")
        eno = getattr(u, "employee_no", "") or ""
        record("读取用户工号 employee_no（按工号加权限、@ 人要用）", bool(eno),
               "读到了（" + eno[:2] + "…）" if eno else "是空的：应用没有「读取工号」权限，或这个人在 Lark 里没填工号，或不在应用的通讯录权限范围内")
        en = bool(getattr(u, "en_name", ""))
        rows.append(("✅" if en else "➖", "读取用户英文名（可选）", "" if en else "读不到不影响：可能这个人在 Lark 里没填英文名；按 @ 姓名找人时括号里的名字对得上就行"))
    else:
        record("读取用户资料", False, short(resp))
else:
    record("读取用户资料", False, "没有配置 OWNER_OPEN_ID / BOT_ALLOWED_OPEN_IDS，没法试")

# 4. user id by email (name -> mailbox -> person)
try:
    from lark_oapi.api.contact.v3 import BatchGetIdUserRequest, BatchGetIdUserRequestBody
    dom = getattr(cfg, "lark_email_domain", "gofo.com")
    resp = lark.client.contact.v3.user.batch_get_id(BatchGetIdUserRequest.builder().user_id_type("open_id").request_body(
        BatchGetIdUserRequestBody.builder().emails([f"no.such.person.check@{dom}"]).build()).build())
    record("按邮箱查用户 ID（@ 的纯文字姓名要用）", resp.success(), "" if resp.success() else short(resp))
except Exception as e:  # noqa: BLE001
    record("按邮箱查用户 ID（@ 的纯文字姓名要用）", False, str(e)[:300])

# 5. what is only proven by use
for what in ("发消息 / 发卡片（im:message:send_as_bot）", "给消息点表情（im:message.reactions）", "撤回机器人自己的消息（im:message:recall）",
             "更新卡片（进度条）（im:message）"):
    rows.append(("➖", what, "这里不试（要真发消息）；机器人日常在用，出错会写进 bot.log"))

print(f"Lark 应用 {cfg.lark_app_id[:6]}… 的权限检查（只读，什么都没发）：\n")
for mark, what, detail in rows:
    print(f"{mark} {what}" + (f"\n     {detail}" if detail else ""))
bad = [r for r in rows if r[0] == "❌"]
print("\n" + ("全部通过。" if not bad else f"有 {len(bad)} 项没通过：把上面「Lark 的原话」里的权限名到开放平台「权限管理」里开通，创建新版本并发布后再跑一次。"))
sys.exit(1 if bad else 0)
