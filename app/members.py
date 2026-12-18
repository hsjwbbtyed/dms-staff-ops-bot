"""List the people in a Lark group, to build an allowlist:  python -m app.members <chat_id>

Prints  open_id=name  lines. Review them, then put the open_ids you want into BOT_ALLOWED_OPEN_IDS
(comma separated). The bot must be a member of the group. Output holds names: don't paste it in public.
"""
from __future__ import annotations

import sys

from lark_oapi.api.im.v1 import GetChatMembersRequest

from .config import Config
from .core.lark import Lark


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        raise SystemExit("usage: python -m app.members <chat_id>")
    client = Lark(Config.from_env()).client
    token, rows = "", []
    while True:
        b = GetChatMembersRequest.builder().chat_id(argv[1]).member_id_type("open_id").page_size(100)
        if token:
            b = b.page_token(token)
        resp = client.im.v1.chat_members.get(b.build())
        if not resp.success():
            raise SystemExit(f"failed: {resp.code} {resp.msg}")
        rows += [(m.member_id, m.name or "") for m in (resp.data.items or [])]
        if not resp.data.has_more:
            break
        token = resp.data.page_token
    for open_id, name in rows:
        print(f"{open_id}={name}")
    print(f"# {len(rows)} members", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv)
