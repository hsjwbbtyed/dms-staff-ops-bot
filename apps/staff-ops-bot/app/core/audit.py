"""Append-only SQLite audit trail shared by all features.

Raises if it cannot write, so a feature can refuse to change DMS without a log entry.
Phone/email are stored masked.
"""
from __future__ import annotations

import logging
import sqlite3
import threading

from .security import mask_email, mask_phone
from ..timeutil import stamps

log = logging.getLogger(__name__)

COLUMNS = {"feature": "TEXT", "requester_open_id": "TEXT", "chat_id": "TEXT", "message_id": "TEXT",
           "phone_masked": "TEXT", "email_masked": "TEXT", "target_kind": "TEXT",
           "target_user_no": "TEXT", "event": "TEXT", "from_status": "TEXT", "to_status": "TEXT",
           "dry_run": "INTEGER", "detail": "TEXT",
           "requester_name": "TEXT", "requester_employee_no": "TEXT", "chat_name": "TEXT",
           # same instant as ts (UTC) in the three zones people read: US Eastern (display), US Pacific, Beijing
           "ts_et": "TEXT", "ts_pt": "TEXT", "ts_bj": "TEXT"}


class Audit:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        # optional (open_id, chat_id) -> {"name","employee_no","chat_name"}; set by the bot
        self.identify = None
        self._conn.execute("CREATE TABLE IF NOT EXISTS audit "
                           "(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT)")
        have = {r[1] for r in self._conn.execute("PRAGMA table_info(audit)")}
        for col, typ in COLUMNS.items():          # also upgrades an older audit.db in place
            if col not in have:
                self._conn.execute(f"ALTER TABLE audit ADD COLUMN {col} {typ}")
        self._conn.execute("CREATE TABLE IF NOT EXISTS marks (kind TEXT NOT NULL, key TEXT NOT NULL, "
                           "ts TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (kind, key))")
        self._conn.execute("DELETE FROM marks WHERE ts < datetime('now', '-2 days')")      # cards expire in minutes
        self._conn.commit()

    def has_mark(self, kind: str, key: str) -> bool:
        """Survives a restart: which card clicks were already executed / which cards were cancelled."""
        with self._lock:
            return self._conn.execute("SELECT 1 FROM marks WHERE kind=? AND key=?", (kind, key)).fetchone() is not None

    def add_mark(self, kind: str, key: str) -> None:
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO marks (kind, key) VALUES (?, ?)", (kind, key))
            self._conn.commit()

    def counts_since(self, hours: int = 24) -> tuple[dict, int]:
        """({event: n} over the last `hours`, number of `attempt` rows that never got an outcome row). Read-only."""
        with self._lock:
            ev = dict(self._conn.execute("SELECT event, COUNT(*) FROM audit WHERE ts > datetime('now', ?) GROUP BY event",
                                         (f"-{int(hours)} hours",)).fetchall())
            lost = self._conn.execute(
                "SELECT COUNT(*) FROM audit a WHERE a.event='attempt' AND a.ts > datetime('now', ?) AND NOT EXISTS ("
                "SELECT 1 FROM audit b WHERE b.id > a.id AND b.message_id = a.message_id AND b.target_user_no = a.target_user_no "
                "AND b.event IN ('ok','verify_failed','dms_error','error','auth_error'))", (f"-{int(hours)} hours",)).fetchone()[0]
        return ev, lost

    def log(self, *, feature: str, event: str, requester: str, chat_id: str, message_id: str = "",
            phone: str = "", email: str = "", target_kind: str = "", target_user_no: str = "",
            from_status: str = "", to_status: str = "", dry_run: bool = False,
            detail: str = "") -> None:
        who: dict = {}
        if self.identify and requester:           # looked up before taking the lock (network call)
            try:
                who = self.identify(requester, chat_id) or {}
            except Exception:  # noqa: BLE001 - a failed lookup must never block the audit write
                log.exception("identity lookup failed")
        t = stamps()
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit (ts,ts_et,ts_pt,ts_bj,feature,requester_open_id,chat_id,message_id,phone_masked,"
                "email_masked,target_kind,target_user_no,event,from_status,to_status,dry_run,detail,"
                "requester_name,requester_employee_no,chat_name) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t["utc"], t["et"], t["pt"], t["bj"], feature, requester, chat_id, message_id, mask_phone(phone) if phone else "",
                 mask_email(email) if email else "", target_kind, target_user_no, event,
                 from_status, to_status, int(dry_run), detail,
                 who.get("name", ""), who.get("employee_no", ""), who.get("chat_name", "")))
            self._conn.commit()
        log.info("audit %s/%s by=%s(%s) in=%s phone=%s email=%s user_no=%s dry_run=%s detail=%s", feature, event,
                 who.get("name") or "-", requester or "-", who.get("chat_name") or chat_id or "-",
                 mask_phone(phone) if phone else "-", mask_email(email) if email else "-",
                 target_user_no or "-", dry_run, detail or "-")
