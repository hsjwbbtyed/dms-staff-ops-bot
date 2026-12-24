from __future__ import annotations

from dataclasses import dataclass

DONE, NOOP, DRY = "done", "noop", "dry"                # success-like
INVALID, NOTFOUND, DENIED = "invalid", "notfound", "denied"   # requester can fix; owner not bothered
ESCALATE = "escalate"                                  # anomaly -> DM the owner
CHOOSE = "choose"                                      # several candidates: a card lets the person pick one
CONFIRM = "confirm"                                    # needs a confirmation card


@dataclass(frozen=True)
class Outcome:
    kind: str
    text: str                 # shown to the requester
    owner_note: str = ""      # extra detail for the owner when kind == ESCALATE


@dataclass(frozen=True)
class Ctx:
    """Who asked, where. Passed to every feature for audit and replies."""
    requester: str     # Lark open_id
    chat_id: str
    message_id: str
    private: bool = False   # sent in a private chat (DM) with the bot
    parent_id: str = ""     # the message this one quotes / replies to ("" = none)
    auto: bool = False      # picked up without an @ (AUTO_DETECT_*): never answers with text, only a confirm / result card
    mentions: tuple = ()    # ((placeholder like "@_user_2", open_id), …) of the people @-mentioned besides the bot


TOKEN_HELP = (
    "怎么换新 token（约 1 分钟）：\n"
    "1. 浏览器登录 DMS；按 F12 打开开发者工具，切到 Network（网络）。\n"
    "2. 刷新页面或点一下菜单，在 Network 里筛选 Fetch/XHR，点任意一条地址含 prod-api 的业务请求"
    "（登录页上的 login-config、captchaImage 没有 token，别点）。\n"
    "3. 右侧 Headers → Request Headers → 找到 Authorization，复制 Bearer 后面那一长串（不要带 Bearer 和空格）。\n"
    "4. 填到环境变量 DMS_TOKEN 并重启机器人。详细图文见仓库 docs/GET_DMS_TOKEN.md。\n"
    "长期方案：配置 DMS_USERNAME / DMS_PASSWORD（专用账号）让机器人自动登录。")
