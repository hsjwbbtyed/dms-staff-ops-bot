"""A live progress bar for anything that works through many people one by one (批量离职, 批量加/减岗位, 批量加菜单权限,
批量多人派送, 批量改在职状态 ...).

`Progress(lark, chat_id, title, dry)` is called as `progress(ok, failed, total, name)` after each person (`name` = who was just
handled, "" = the final call). It sends ONE card when the work starts and replaces it about every 1.5 s (Lark limits card
updates), always on the last call. Small jobs (fewer than `MIN_TOTAL` people) get no bar. A Lark that cannot send / update
cards (the Sage proxy) simply shows nothing: the bar is a courtesy, it can never fail the job.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger(__name__)
BAR = 20
MIN_TOTAL = 3
EVERY_S = 1.5


def progress_card(title: str, ok: int, failed: int, total: int, finished: bool = False, current: str = "", dry: bool = False) -> dict:
    handled = min(total, ok + failed)
    pct = int(100 * handled / total) if total else 100
    filled = round(BAR * handled / total) if total else BAR
    bar = "█" * filled + "░" * (BAR - filled)
    head = f"{title} · " + ("已完成" if finished and not failed else "已结束（有失败）" if finished else "进行中…")
    lines = [f"**{bar}　{pct}%**", f"已处理 **{handled} / {total}**　✅ 成功 {ok}　" + (f"❌ 失败 {failed}　" if failed else "") + f"⏳ 剩余 {total - handled}"]
    if current and not finished:
        lines.append(f"刚处理：{current}")
    return {"config": {"wide_screen_mode": True, "update_multi": True},
            "header": {"title": {"tag": "plain_text", "content": head + ("（试运行）" if dry else "")},
                       "template": "green" if finished and not failed else "orange" if not finished else "red"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}}]}


class Progress:
    def __init__(self, lark, chat_id: str, title: str, dry: bool = False):
        self.lark, self.chat_id, self.title, self.dry = lark, chat_id, title, dry
        self.msg = ""
        self.last = 0.0
        self.shown = -1
        self.send = getattr(lark, "send_card_id", None)
        self.update = getattr(lark, "update_card", None)

    def __call__(self, ok: int, failed: int, total: int, name: str = "") -> None:
        if not (self.send and self.update) or total < MIN_TOTAL:
            return
        handled = ok + failed
        finished = name == "" and handled >= total > 0
        try:
            card = progress_card(self.title, ok, failed, total, finished, name, self.dry)
            if not self.msg:
                self.msg = self.send(self.chat_id, card) or "-"
            elif self.msg != "-" and (finished or time.monotonic() - self.last >= EVERY_S) and handled != self.shown:
                self.update(self.msg, card)
            else:
                return
            self.last, self.shown = time.monotonic(), handled
        except Exception:  # noqa: BLE001 - the bar is a courtesy
            log.exception("progress card failed")
