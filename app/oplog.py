"""Print the most recent operation-log rows:  python -m app.oplog [N] [path-to-audit.db]

Columns: time (UTC), who (name / Lark open_id / employee no), where (chat name / chat_id),
what (feature/event, target employee no, masked phone) and the outcome detail.
"""
from __future__ import annotations

import os
import sqlite3
import sys

from .core.audit import Audit


def main(argv: list[str]) -> None:
    n = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 30
    path = argv[2] if len(argv) > 2 else os.getenv("AUDIT_DB_PATH", "audit.db")
    Audit(path)                       # upgrades an older audit.db (adds the new columns) before reading
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM audit ORDER BY rowid DESC LIMIT ?", (n,)).fetchall()
    for r in reversed(rows):
        print(f"{r['ts']} UTC | {r['requester_name'] or '-'} / {r['requester_open_id'] or '-'} / "
              f"工号 {r['requester_employee_no'] or '-'} | {r['chat_name'] or '-'} ({r['chat_id'] or '-'}) | "
              f"{r['feature'] or '-'}/{r['event']} target={r['target_user_no'] or '-'} "
              f"phone={r['phone_masked'] or '-'} | {r['detail'] or ''}")


if __name__ == "__main__":
    main(sys.argv)
