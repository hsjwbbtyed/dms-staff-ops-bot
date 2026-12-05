"""Back a driver's 派送任务 and waybills up before the bot changes what he belongs to.

Why: in DMS a task hangs on the driver AND his 车队 (the task's delivery org). Moving or removing the driver can make
his tasks disappear from his list; this copy says exactly what they were (task numbers, waybill numbers, areas) so
they can be put back. The copy goes into the audit database (table task_backup); a copy that cannot be made or stored
stops the change (the caller refuses to write)."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

from ..timeutil import now_utc

log = logging.getLogger(__name__)
# TASK_BACKUP_WORKERS: how many tasks' waybills are fetched at the same time. TASK_BACKUP_MAX_TASKS: 0 = every task
# (full backup, the default); N = waybills only for the newest N tasks (the task list itself is always complete).
WORKERS = int(os.getenv("TASK_BACKUP_WORKERS", "6") or 6)
MAX_TASKS_WITH_WAYBILLS = int(os.getenv("TASK_BACKUP_MAX_TASKS", "0") or 0)
KEEP_DAYS = 365


class TaskBackupError(Exception):
    pass


class TaskBackup:
    def __init__(self, dms, path: str):
        self.dms = dms
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS task_backup (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, feature TEXT, "
            "requester TEXT, user_id_str TEXT, user_no TEXT, user_name TEXT, label TEXT, tasks INTEGER, waybills INTEGER, "
            "truncated INTEGER, raw TEXT)")
        self._conn.execute("DELETE FROM task_backup WHERE ts < datetime('now', ?)", (f"-{KEEP_DAYS} days",))
        self._conn.commit()

    def count(self, driver_id: int) -> tuple[int, int]:
        """(tasks, waybills) the driver has right now: one quick call, for the confirm card."""
        rows = self.dms.driver_tasks(driver_id)
        return len(rows), sum(int(r.get("waybillCount") or 0) for r in rows)

    def preview(self, feature: str, requester: str, detail: dict, label: str, what: str) -> tuple[str, int, int, bool]:
        """Called while the confirm card is being built: copy his tasks and waybills NOW (so they are saved even if the card is
        cancelled or ignored) and return (card line, tasks, waybills, ok). The line is "" when he has no tasks. A failure never
        blocks the card (the write step copies again and refuses when it cannot)."""
        try:
            n_tasks, n_way = self.save(feature, requester, detail, f"[确认卡] {label}", store_empty=False)
        except Exception:  # noqa: BLE001
            log.exception("task preview backup failed")
            return ("⚠️ 暂时查不到他名下的派送任务，也没能先备份。点确认时机器人会再试一次，如果还是不行，就不会做任何修改。", 0, 0, False)
        if not n_tasks:
            return "", 0, 0, True
        return (f"⚠️ 他名下现有 **{n_tasks} 个派送任务**（共 **{n_way} 个运单**）。{what}后这些任务在 DMS 里可能看不到。"
                "机器人已经把任务和运单完整备份下来（点确认时还会再备份一次最新的），请确认已安排好再点确认。", n_tasks, n_way, True)

    def save(self, feature: str, requester: str, detail: dict, label: str, store_empty: bool = True) -> tuple[int, int]:
        try:
            driver_id = int(detail["userId"])
            tasks = self.dms.driver_tasks(driver_id)
            tasks.sort(key=lambda r: int(r.get("id") or 0), reverse=True)
            fetch = tasks[:MAX_TASKS_WITH_WAYBILLS] if MAX_TASKS_WITH_WAYBILLS > 0 else tasks
            with ThreadPoolExecutor(max_workers=WORKERS) as ex:
                lists = list(ex.map(lambda t: self.dms.task_waybills(int(t["id"])), fetch))
        except Exception as e:  # noqa: BLE001 - whatever went wrong, no backup means no change
            log.exception("task backup failed")
            raise TaskBackupError(str(e)) from e
        if not tasks and not store_empty:
            return 0, 0
        waybills = {str(t["id"]): wl for t, wl in zip(fetch, lists)}
        n_way = sum(len(v) for v in waybills.values())
        raw = json.dumps({"driver": {"userId": detail.get("userId"), "userNo": detail.get("userNo"),
                                     "userName": detail.get("userName"),
                                     "phoneNumber": detail.get("phoneNumber")},
                          "tasks": tasks, "waybills": waybills}, ensure_ascii=False, default=str)
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO task_backup (ts, feature, requester, user_id_str, user_no, user_name, label, tasks, waybills, "
                    "truncated, raw) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (now_utc().strftime("%Y-%m-%d %H:%M:%S"), feature, requester, str(detail.get("userId", "")),
                     str(detail.get("userNo", "")), str(detail.get("userName", "")), label[:300], len(tasks), n_way,
                     int(len(tasks) > len(fetch)), raw))
                self._conn.commit()
        except Exception as e:  # noqa: BLE001
            log.exception("task backup could not be stored")
            raise TaskBackupError(str(e)) from e
        return len(tasks), n_way
