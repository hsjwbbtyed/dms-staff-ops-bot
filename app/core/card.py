"""Pieces shared by the confirm cards: the 取消 button and the card that replaces a cancelled one."""
from __future__ import annotations

import time

CANCEL_ACT = "cancel"


def cancel_button(requester: str, of: str, kid: str) -> dict:
    """`of` = the feature act the card belongs to (reset / grant / fleet); `kid` = the id the confirm button
    dedupes on (employee id for reset, nonce for grant / fleet), so cancel and confirm share one key."""
    return {"tag": "button", "type": "default", "text": {"tag": "plain_text", "content": "取消"},
            "value": {"act": CANCEL_ACT, "requester": requester, "of": of, "kid": kid}}


def with_cancel(card: dict, requester: str, of: str, kid: str) -> dict:
    """Append the cancel button next to the confirm button (elements[1] is the action row of every confirm card)."""
    actions = card["elements"][1]["actions"]
    actions[0]["value"]["ts"] = int(time.time())       # the confirm button expires (CARD_TTL_S)
    actions.append(cancel_button(requester, of, kid))
    return card


def cancelled_card(summary: str) -> dict:
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "已取消"}, "template": "grey"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md",
                                                 "content": f"{summary}\n\n**发起人已取消，没有做任何修改。**如需继续，请重新发起。"}}]}
