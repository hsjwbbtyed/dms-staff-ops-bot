"""Messages to the owner that must not flood the private chat.

* `fault(text)`: a real fault (DMS down, an exception, a write that may be half done). The first one of its kind goes out
  at once; the same kind again within `window_s` is only counted, and `tick()` sends one "N more" line when the window ends.
  "Same kind" = the first two lines with every number blanked out, so ten people hitting the same outage are one kind.
* `note(...)`: a reply that gave the asker no result (not found / not understood / refused). Nothing is sent at once;
  `tick()` sends ONE digest per `digest_s`: how many of each kind, with a few of the original commands (phones masked).
  Several people hitting the same "not found" is the sign of a bot defect rather than a typo.
"""
from __future__ import annotations

import logging
import re
import threading
import time

from .timeutil import fmt, now_utc
from collections import Counter, defaultdict
from typing import Callable

log = logging.getLogger(__name__)

KIND_NAME = {"notfound": "没查到", "invalid": "没看懂/格式不对", "denied": "被拒绝/没权限"}
MAX_GROUPS, MAX_SAMPLES, MAX_PER_GROUP = 15, 3, 10


def _signature(text: str) -> str:
    head = "\n".join(text.splitlines()[:2])
    return re.sub(r"\d+", "#", head)[:160]


def mask_command(text: str) -> str:
    """The original message for a sample line: phone numbers (7+ digits) and mailboxes are masked, employee numbers stay."""
    text = re.sub(r"@_user_\d+", "", text)
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", lambda m: m.group(0)[:2] + "***@" + m.group(0).split("@")[-1], text)
    text = re.sub(r"\d{7,}", lambda m: m.group(0)[:3] + "***" + m.group(0)[-4:] if len(m.group(0)) >= 10 else "***", text)
    return " ".join(text.split())[:50]


class OwnerAlerts:
    def __init__(self, send: Callable[[str], object], window_s: float = 600, digest_s: float = 3600,
                 clock: Callable[[], float] = time.time, describe: Callable[[str, str], str] | None = None):
        self._send, self.window_s, self.digest_s, self._clock = send, window_s, digest_s, clock
        self._describe = describe                           # (open_id, chat_id) -> "姓名 · 群名", resolved when the digest is built
        self._lock = threading.Lock()
        self._faults: dict[str, dict] = {}                  # signature -> {sent_at, suppressed, head}
        self._notes: list[tuple] = []   # (kind, feature, normalised reply, masked command, (open_id, chat_id, time text))
        self._digest_at = clock()
        self.counters: Counter = Counter()                  # since the last daily heartbeat: faults / merged repeats / no-result replies

    # ---------------------------------------------------------------- real faults
    def fault(self, text: str) -> None:
        sig, now = _signature(text), self._clock()
        with self._lock:
            self.counters["faults"] += 1
            e = self._faults.get(sig)
            if e is not None and now - e["sent_at"] < self.window_s:
                e["suppressed"] += 1
                return
            extra = e["suppressed"] if e else 0
            self._faults[sig] = {"sent_at": now, "suppressed": 0, "head": text.splitlines()[0][:80] if text else ""}
        if extra:
            text += f"\n（上一个 {int(self.window_s // 60)} 分钟内同类错误还出现了 {extra} 次，已合并）"
        self._send(text)

    # ---------------------------------------------------------------- no-result replies
    def note(self, kind: str, feature: str, reply: str, command: str, who: tuple = ("", "")) -> None:
        """`who`: (requester open_id, chat_id) of the asker, so the digest says who asked and where."""
        when = fmt(now_utc(), abbr=False)[5:16]            # "12-06 13:18" Eastern, the same clock as bot.log
        with self._lock:
            self.counters["notes"] += 1
            self._notes.append((kind, feature or "-", re.sub(r"\d{6,}", "#", reply.replace("\n", " "))[:60], mask_command(command),
                                (who[0], who[1], when)))
            del self._notes[:-2000]                         # bounded: a flood never grows memory without limit

    # ---------------------------------------------------------------- timer
    def tick(self) -> None:
        now = self._clock()
        merged = []
        with self._lock:
            for sig, e in list(self._faults.items()):
                if e["suppressed"] and now - e["sent_at"] >= self.window_s:
                    merged.append(f"⚠️ 同类错误在上一个 {int(self.window_s // 60)} 分钟内又出现 {e['suppressed']} 次（已合并）\n{e['head']}")
                    e["sent_at"], e["suppressed"] = now, 0
                elif not e["suppressed"] and now - e["sent_at"] >= 3600:
                    del self._faults[sig]                   # idle for an hour: forget it
            due = self.digest_s > 0 and now - self._digest_at >= self.digest_s
            notes = []
            if due:
                notes, self._notes, self._digest_at = self._notes, [], now
        for m in merged:
            self._send(m)
        if notes:
            self._send(self._digest_text(notes))

    def _digest_text(self, notes) -> str:
        groups: dict[tuple, list] = defaultdict(list)
        for kind, feature, reply, cmd, who in notes:
            groups[(kind, feature, reply)].append((cmd, who))
        ranked = sorted(groups.items(), key=lambda kv: -len(kv[1]))
        cache: dict[tuple, str] = {}

        def asker(open_id: str, chat_id: str) -> str:
            if not (open_id or chat_id):
                return "-"
            if (open_id, chat_id) not in cache:
                try:
                    cache[(open_id, chat_id)] = self._describe(open_id, chat_id) if self._describe else f"{open_id} · {chat_id}"
                except Exception:  # noqa: BLE001 - names are a courtesy; the ids still find the person
                    log.exception("could not describe asker")
                    cache[(open_id, chat_id)] = f"{open_id} · {chat_id}"
            return cache[(open_id, chat_id)]
        lines = [f"📋 过去 {max(1, int(self.digest_s // 3600))} 小时没有给出结果的回复，共 {len(notes)} 条（{len(groups)} 类）"]
        for (kind, feature, reply), cmds in ranked[:MAX_GROUPS]:
            lines.append(f"· ×{len(cmds)} [{KIND_NAME.get(kind, kind)}] {feature}：{reply}")
            for cmd, (oid, cid, when) in cmds[:MAX_PER_GROUP]:         # every one: when, who, which chat, what was typed
                lines.append(f"    {when} · {asker(oid, cid)} · {cmd}")
            if len(cmds) > MAX_PER_GROUP:
                lines.append(f"    …另有 {len(cmds) - MAX_PER_GROUP} 条没有列出")
        if len(ranked) > MAX_GROUPS:
            lines.append(f"· 另有 {len(ranked) - MAX_GROUPS} 类没有列出")
        lines.append("同一类反复出现，多半是机器人没认出这种写法，不是用户输错，请看一下。")
        return "\n".join(lines)
