"""Look at the full employee-record copies the bot stored before each change (read-only):
    python -m app.backup [--user-no=496358] [--days=30] [--show=<id>] [--db=audit.db]
Without --show it lists (id, time, who, feature, what); with --show=<id> it prints that raw record as JSON,
which is what DMS held right before the bot wrote. Holds real phone numbers and names: keep audit.db private."""
from __future__ import annotations

import os
import sqlite3
import sys

from .core.undo import UndoStore
from .timeutil import utc_text_to_et


def main(argv: list[str]) -> None:
    opts = {a[2:].split("=", 1)[0]: a.split("=", 1)[1] for a in argv[1:] if a.startswith("--") and "=" in a}
    path = opts.get("db") or os.getenv("AUDIT_DB_PATH", "audit.db")
    UndoStore(path)                                    # creates the table on an older audit.db
    conn = sqlite3.connect(path)
    if opts.get("show", "").isdigit():
        row = conn.execute("SELECT raw FROM backup WHERE id=?", (int(opts["show"]),)).fetchone()
        print(row[0] if row else "没有这条备份。")
        return
    where, params = [], []
    if opts.get("user-no"):
        where.append("user_no = ?")
        params.append(opts["user-no"])
    if opts.get("days", "").isdigit():
        where.append("ts >= datetime('now', ?)")
        params.append(f"-{int(opts['days'])} days")
    sql = "SELECT id, ts, requester, feature, user_no, label FROM backup" + (" WHERE " + " AND ".join(where) if where else "")
    for r in conn.execute(sql + " ORDER BY id DESC LIMIT 100", params).fetchall()[::-1]:
        print(f"#{r[0]} | {utc_text_to_et(r[1])} | 工号 {r[4] or '-'} | {r[3]} | {r[5]} | by {r[2] or '-'}")


if __name__ == "__main__":
    main(sys.argv)
