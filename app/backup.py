"""Look at the full employee-record copies the bot stored before each change (read-only):
    python -m app.backup [--phone=7725550001] [--name=Xuran] [--user-no=496358] [--days=30] [--show=<id>] [--db=audit.db]
Find a driver by --phone=<号码，后几位也行> or --name=<名字的一部分>; --user-no=<员工编号> also works.
Tasks:  python -m app.backup --tasks [--phone=… | --name=… | --user-no=…] [--export=DIR]  lists the 派送任务/运单 copies taken before a change
(--export writes one JSON file per copy, named 姓名_员工编号_时间.json).
Without --show it lists (id, time, who, feature, what); with --show=<id> it prints that raw record as JSON,
which is what DMS held right before the bot wrote. Holds real phone numbers and names: keep audit.db private."""
from __future__ import annotations

import os
import sqlite3
import sys

from .core.undo import UndoStore
from .timeutil import utc_text_to_et


def _filters(opts: dict, name_col: str, phone_col: str = "raw") -> tuple[list[str], list]:
    """--phone (digits, any formatting; the full number or its last digits), --name (part of the name, any case),
    --user-no (DMS 员工编号). External drivers are normally found by phone or name."""
    import re
    where, params = [], []
    if opts.get("phone"):
        digits = re.sub(r"\D", "", opts["phone"])
        where.append(f"{phone_col} LIKE ?")
        params.append(f"%{digits}%")
    if opts.get("name"):
        where.append(f"({name_col} LIKE ?)" if phone_col != "raw" else f"(raw LIKE ? OR {name_col} LIKE ?)")
        params += [f"%{opts['name']}%"] * (1 if phone_col != "raw" else 2)
    if opts.get("user-no"):
        where.append("user_no = ?")
        params.append(opts["user-no"])
    if opts.get("days", "").isdigit():
        where.append("ts >= datetime('now', ?)")
        params.append(f"-{int(opts['days'])} days")
    return where, params


def main(argv: list[str]) -> None:
    if "--tasks" in argv:
        return tasks_main(argv)
    opts = {a[2:].split("=", 1)[0]: a.split("=", 1)[1] for a in argv[1:] if a.startswith("--") and "=" in a}
    path = opts.get("db") or os.getenv("AUDIT_DB_PATH", "audit.db")
    UndoStore(path)                                    # creates the table on an older audit.db
    conn = sqlite3.connect(path)
    if opts.get("show", "").isdigit():
        row = conn.execute("SELECT raw FROM backup WHERE id=?", (int(opts["show"]),)).fetchone()
        print(row[0] if row else "没有这条备份。")
        return
    where, params = _filters(opts, "''")
    sql = "SELECT id, ts, requester, feature, user_no, label FROM backup" + (" WHERE " + " AND ".join(where) if where else "")
    found = conn.execute(sql + " ORDER BY id DESC LIMIT 100", params).fetchall()
    if not found:
        total = conn.execute("SELECT COUNT(*) FROM backup").fetchone()[0]
        print(f"没有找到符合条件的备份（库 {path} 里一共有 {total} 份）。")
    for r in found[::-1]:
        print(f"#{r[0]} | {utc_text_to_et(r[1])} | 工号 {r[4] or '-'} | {r[3]} | {r[5]} | by {r[2] or '-'}")


def tasks_main(argv: list[str]) -> None:
    import json
    import re
    opts = {a[2:].split("=", 1)[0]: a.split("=", 1)[1] for a in argv[1:] if a.startswith("--") and "=" in a}
    path = opts.get("db") or os.getenv("AUDIT_DB_PATH", "audit.db")
    from .core.tasks import TaskBackup, decode
    TaskBackup(None, path)
    conn = sqlite3.connect(path)
    where, params = _filters(opts, "user_name", "user_phone")
    rows = conn.execute("SELECT id, ts, user_no, user_name, label, tasks, waybills, truncated, requester, raw FROM task_backup"
                        + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT 100", params).fetchall()
    if not rows:
        total = conn.execute("SELECT COUNT(*) FROM task_backup").fetchone()[0]
        print(f"没有找到符合条件的任务备份（库 {path} 里一共有 {total} 份）。"
              "只有机器人真的执行了换车队 / 移除岗位 / 离职之类会让人失去车队或岗位的操作，才会生成备份。")
    for r in rows[::-1]:
        print(f"#{r[0]} | {utc_text_to_et(r[1])} | 工号 {r[2]} {r[3]} | {r[4]} | {r[5]} 个任务 {r[6]} 个运单"
              f"{'（运单只存了最新的任务）' if r[7] else ''} | by {r[8] or '-'}")
        if opts.get("export"):
            os.makedirs(opts["export"], exist_ok=True)
            name = re.sub(r"[^\w.-]+", "_", f"{r[3]}_{r[2]}_{r[1]}") + ".json"          # 姓名_员工编号_时间
            with open(os.path.join(opts["export"], name), "w", encoding="utf-8") as f:
                f.write(decode(r[9]))
            os.chmod(os.path.join(opts["export"], name), 0o600)


if __name__ == "__main__":
    main(sys.argv)
