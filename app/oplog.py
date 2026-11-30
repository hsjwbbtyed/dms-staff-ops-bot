"""Print the most recent operation-log rows:  python -m app.oplog [N] [path-to-audit.db] [--all-zones]

Columns: time (US Eastern), who (name / Lark open_id / employee no), where (chat name / chat_id),
what (feature/event, target employee no, masked phone) and the outcome detail.
"""
from __future__ import annotations

import os
import sqlite3
import sys

from .core.audit import Audit
from .timeutil import utc_text_to_et


def main(argv: list[str]) -> None:
    args = [a for a in argv[1:] if not a.startswith("--")]
    n = int(args[0]) if args and args[0].isdigit() else 30
    path = args[1] if len(args) > 1 else os.getenv("AUDIT_DB_PATH", "audit.db")
    Audit(path)                       # upgrades an older audit.db (adds the new columns) before reading
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM audit ORDER BY rowid DESC LIMIT ?", (n,)).fetchall()
    if "--all-zones" in argv:                                   # also show US Pacific and Beijing time
        for r in reversed(rows):
            print(f"{r['ts_et'] or '-'} | {r['ts_pt'] or '-'} | {r['ts_bj'] or '-'} | {r['feature'] or '-'}/{r['event']}")
        return
    for r in reversed(rows):
        et = r["ts_et"] or utc_text_to_et(r["ts"])        # rows from before the zone columns: convert the UTC text
        print(f"{et} | {r['requester_name'] or '-'} / {r['requester_open_id'] or '-'} / "
              f"工号 {r['requester_employee_no'] or '-'} | {r['chat_name'] or '-'} ({r['chat_id'] or '-'}) | "
              f"{r['feature'] or '-'}/{r['event']} target={r['target_user_no'] or '-'} "
              f"phone={r['phone_masked'] or '-'} | {r['detail'] or ''}")


if __name__ == "__main__":
    main(sys.argv)
