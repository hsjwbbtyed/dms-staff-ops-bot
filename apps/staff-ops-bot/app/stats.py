"""Usage report from the audit log (read-only):
    python -m app.stats [--days=30] [--since=YYYY-MM-DD] [--exclude=<open_id>[,<open_id>]] [--db=audit.db]
Shows, per feature: how many requests (distinct messages) the bot handled, from how many different people,
and how many real DMS changes succeeded (event=ok, not dry-run). By default the owner (OWNER_OPEN_ID)
is counted separately as "self", so "others" is the number to quote. Only covers the time since audit.db was created.
"""
from __future__ import annotations

import os
import sqlite3
import sys

from .core.audit import Audit

# features whose "ok" does not change anything in DMS
NOT_CHANGES = {"query", "query_org", "recall_msg", "chat_whitelist", "help", "menu"}
NOT_CALLS = {"chat_whitelist"}


def report(path: str, days: int | None = None, since: str = "", exclude: set[str] | None = None) -> str:
    Audit(path)
    conn = sqlite3.connect(path)
    where, params = ["1=1"], []
    if since:
        where.append("ts >= ?")
        params.append(since)
    elif days:
        where.append("ts >= datetime('now', ?)")
        params.append(f"-{days} days")
    rows = conn.execute(
        "SELECT feature, event, dry_run, requester_open_id, COALESCE(NULLIF(message_id,''), 'row'||id) "
        f"FROM audit WHERE {' AND '.join(where)}", params).fetchall()
    first = conn.execute("SELECT MIN(ts) FROM audit").fetchone()[0]
    exclude = {e.lower() for e in (exclude or set()) if e}
    feats: dict[str, dict] = {}
    for feat, event, dry, who, msg in rows:
        feat = feat or "-"
        if feat in NOT_CALLS:
            continue
        mine = (who or "").lower() in exclude
        f = feats.setdefault(feat, {"calls": {True: set(), False: set()}, "people": set(), "ok": {True: 0, False: 0}})
        f["calls"][mine].add(msg)
        if not mine and who:
            f["people"].add(who)
        if event == "ok" and not dry and feat not in NOT_CHANGES:
            f["ok"][mine] += 1
    lines = [f"审计库最早记录：{first or '-'}（只统计这之后的数据）",
             f"{'功能':<16}{'他人调用':>8}{'自己调用':>8}{'调用人数':>8}{'他人成功改动':>12}{'自己成功改动':>12}"]
    tot = [0, 0, 0, 0]
    people: set[str] = set()
    for feat, f in sorted(feats.items(), key=lambda kv: -len(kv[1]["calls"][False])):
        o, s = len(f["calls"][False]), len(f["calls"][True])
        lines.append(f"{feat:<16}{o:>8}{s:>8}{len(f['people']):>8}{f['ok'][False]:>12}{f['ok'][True]:>12}")
        tot = [tot[0] + o, tot[1] + s, tot[2] + f["ok"][False], tot[3] + f["ok"][True]]
        people |= f["people"]
    lines.append(f"{'合计':<16}{tot[0]:>8}{tot[1]:>8}{len(people):>8}{tot[2]:>12}{tot[3]:>12}")
    lines.append("说明：调用=按消息去重（同一条消息的多步只算一次；查询类也算调用）；成功改动=真正写入 DMS 且校验通过的次数，"
                 "不含 dry-run、查询、撤回机器人消息。一次多人/多号码指令里每个人记一次改动。")
    return "\n".join(lines)


def main(argv: list[str]) -> None:
    opts = {a[2:].split("=", 1)[0]: a.split("=", 1)[1] for a in argv[1:] if a.startswith("--") and "=" in a}
    owner = os.getenv("OWNER_OPEN_ID", "")
    ex = set((opts.get("exclude") or owner).split(","))
    days = int(opts["days"]) if opts.get("days", "").isdigit() else None
    print(report(opts.get("db") or os.getenv("AUDIT_DB_PATH", "audit.db"), days, opts.get("since", ""), ex))


if __name__ == "__main__":
    main(sys.argv)
