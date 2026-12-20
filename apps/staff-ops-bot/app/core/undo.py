"""Snapshots for 撤回 (undo). Before a feature changes an employee in DMS it stores the employee's state
(status + every organisation with its posts); after the write it stores the state it read back. 撤回 restores the
stored "before" state of the latest step, and repeating it goes one step further back.

Kept per employee: the newest KEEP rows (the requirement is at least two steps). Lives in the audit database file,
separate table. Nothing here talks to DMS."""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass

from ..timeutil import ET, fmt, now_utc

KEEP = 10                     # snapshots kept per employee (>= 2 steps back)
BACKUP_DAYS = 365             # full copies of the employee record are kept this long (not pruned by count)


def state_of(detail: dict) -> dict:
    """The part of an employee record that the bot changes, in a comparable form."""
    groups = []
    for g in detail.get("baseUserGroupsInfoVOS") or []:
        groups.append({"groupId": int(g["groupId"]), "postList": sorted(int(p) for p in g.get("postList") or [])})
    groups.sort(key=lambda g: g["groupId"])
    return {"status": str(detail.get("status", "")), "dtos": groups, "multi": 1 if str(detail.get("isMultiDelivery") or 0) in ("1", "True", "true") else 0}


def same_state(a: dict, b: dict) -> bool:
    x, y = state_of_normal(a), state_of_normal(b)
    if x["multi"] is None or y["multi"] is None:          # an old snapshot without the 多人派送 switch
        x, y = {**x, "multi": None}, {**y, "multi": None}
    return x == y


def state_of_normal(s: dict) -> dict:
    return {"status": str(s.get("status", "")), "multi": s.get("multi"),
            "dtos": sorted(({"groupId": int(g["groupId"]), "postList": sorted(int(p) for p in g.get("postList") or [])}
                            for g in s.get("dtos") or []), key=lambda g: g["groupId"])}


@dataclass(frozen=True)
class Entry:
    id: int
    ts: str
    feature: str
    requester: str
    user_id_str: str
    user_no: str
    label: str
    before: dict
    after: dict
    state: str                 # pending | applied | undone | failed

    @property
    def when(self) -> str:
        try:
            from datetime import datetime, timezone
            return fmt(datetime.strptime(self.ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc), ET)
        except ValueError:
            return self.ts


class UndoStore:
    def __init__(self, path: str, keep: int = KEEP):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self.keep = max(2, keep)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS undo (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, feature TEXT, "
            "requester TEXT, user_id_str TEXT, user_no TEXT, label TEXT, before TEXT, after TEXT, state TEXT)")
        # full, raw copy of the employee record as DMS returned it right before each bot write (everything the record
        # holds, not just status/organisations): for manual recovery and forensics, never read by 撤回
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS backup (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, undo_id INTEGER, feature TEXT, "
            "requester TEXT, user_id_str TEXT, user_no TEXT, label TEXT, raw TEXT)")
        self._conn.execute("DELETE FROM backup WHERE ts < datetime('now', ?)", (f"-{BACKUP_DAYS} days",))
        self._conn.commit()

    @staticmethod
    def _entry(r) -> Entry:
        return Entry(r[0], r[1], r[2], r[3], r[4], r[5], r[6], json.loads(r[7] or "{}"), json.loads(r[8] or "{}"), r[9])

    _COLS = "id, ts, feature, requester, user_id_str, user_no, label, before, after, state"

    def snapshot(self, feature: str, requester: str, user_id_str: str, detail: dict, label: str) -> int:
        """Store the state BEFORE a write. Raises when it cannot (the caller must then not write)."""
        ts = now_utc().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO undo (ts, feature, requester, user_id_str, user_no, label, before, after, state) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, feature, requester, str(user_id_str), str(detail.get("userNo", "")), label[:300],
                 json.dumps(state_of(detail)), "{}", "pending"))
            self._conn.execute(
                "INSERT INTO backup (ts, undo_id, feature, requester, user_id_str, user_no, label, raw) VALUES (?,?,?,?,?,?,?,?)",
                (ts, int(cur.lastrowid), feature, requester, str(user_id_str), str(detail.get("userNo", "")), label[:300],
                 json.dumps(detail, ensure_ascii=False, default=str)))
            self._conn.commit()           # one commit: no write to DMS without both rows
            return int(cur.lastrowid)

    def applied(self, sid: int, after_detail: dict) -> None:
        with self._lock:
            self._conn.execute("UPDATE undo SET state='applied', after=? WHERE id=?",
                               (json.dumps(state_of(after_detail)), sid))
            uid = self._conn.execute("SELECT user_id_str FROM undo WHERE id=?", (sid,)).fetchone()
            if uid:
                self._conn.execute(
                    "DELETE FROM undo WHERE user_id_str=? AND id NOT IN "
                    "(SELECT id FROM undo WHERE user_id_str=? ORDER BY id DESC LIMIT ?)", (uid[0], uid[0], self.keep))
            self._conn.commit()

    def failed(self, sid: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE undo SET state='failed' WHERE id=?", (sid,))
            self._conn.commit()

    def undone(self, sid: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE undo SET state='undone' WHERE id=?", (sid,))
            self._conn.commit()

    def get(self, sid: int) -> Entry | None:
        with self._lock:
            r = self._conn.execute(f"SELECT {self._COLS} FROM undo WHERE id=?", (sid,)).fetchone()
        return self._entry(r) if r else None

    def steps(self, user_id_str: str, limit: int = 2) -> list[Entry]:
        """The employee's steps that can still be undone, newest first."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._COLS} FROM undo WHERE user_id_str=? AND state='applied' ORDER BY id DESC LIMIT ?",
                (user_id_str, limit)).fetchall()
        return [self._entry(r) for r in rows]

    def last_by(self, requester: str) -> Entry | None:
        with self._lock:
            r = self._conn.execute(
                f"SELECT {self._COLS} FROM undo WHERE requester=? AND state='applied' ORDER BY id DESC LIMIT 1",
                (requester,)).fetchone()
        return self._entry(r) if r else None

    # ---- changes the bot made that cannot be undone (加菜单权限 / 重置密码 / 创建账号): remembered so that a bare 撤回
    # never reaches past them to an OLDER step ("my last change" must mean my last change)
    def note(self, feature: str, requester: str, label: str, payload: dict | None = None) -> None:
        ts = now_utc().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._conn.execute(
                "INSERT INTO undo (ts, feature, requester, user_id_str, user_no, label, before, after, state) "
                "VALUES (?,?,?,?,?,?,?,?,?)", (ts, feature, requester, "", "", label[:300], json.dumps(payload or {}), "{}", "noundo"))
            self._conn.execute(
                "DELETE FROM undo WHERE state='noundo' AND requester=? AND id NOT IN "
                "(SELECT id FROM undo WHERE state='noundo' AND requester=? ORDER BY id DESC LIMIT 20)", (requester, requester))
            self._conn.commit()

    def latest_by(self, requester: str) -> Entry | None:
        """The requester's newest change of any kind: an undoable step (applied) or a noted one that cannot be undone."""
        with self._lock:
            r = self._conn.execute(
                f"SELECT {self._COLS} FROM undo WHERE requester=? AND state IN ('applied','noundo') ORDER BY id DESC LIMIT 1",
                (requester,)).fetchone()
        return self._entry(r) if r else None
