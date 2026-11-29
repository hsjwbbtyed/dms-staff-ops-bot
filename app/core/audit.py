"""Append-only SQLite audit trail shared by all features.

Raises if it cannot write, so a feature can refuse to change DMS without a log entry.
Phone/email are stored masked.
"""
from __future__ import annotations

import logging
import sqlite3
import threading

from .security import mask_email, mask_phone

log = logging.getLogger(__name__)

COLUMNS = {"feature": "TEXT", "requester_open_id": "TEXT", "chat_id": "TEXT", "message_id": "TEXT",
           "phone_masked": "TEXT", "email_masked": "TEXT", "target_kind": "TEXT",
           "target_user_no": "TEXT", "event": "TEXT", "from_status": "TEXT", "to_status": "TEXT",
           "dry_run": "INTEGER", "detail": "TEXT"}


class Audit:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.execute("CREATE TABLE IF NOT EXISTS audit "
                           "(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT)")
        have = {r[1] for r in self._conn.execute("PRAGMA table_info(audit)")}
        for col, typ in COLUMNS.items():          # also upgrades an older audit.db in place
            if col not in have:
                self._conn.execute(f"ALTER TABLE audit ADD COLUMN {col} {typ}")
        self._conn.commit()

    def log(self, *, feature: str, event: str, requester: str, chat_id: str, message_id: str = "",
            phone: str = "", email: str = "", target_kind: str = "", target_user_no: str = "",
            from_status: str = "", to_status: str = "", dry_run: bool = False,
            detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit (ts,feature,requester_open_id,chat_id,message_id,phone_masked,"
                "email_masked,target_kind,target_user_no,event,from_status,to_status,dry_run,detail) "
                "VALUES (datetime('now'),?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (feature, requester, chat_id, message_id, mask_phone(phone) if phone else "",
                 mask_email(email) if email else "", target_kind, target_user_no, event,
                 from_status, to_status, int(dry_run), detail))
            self._conn.commit()
        log.info("audit %s/%s phone=%s email=%s user_no=%s dry_run=%s detail=%s", feature, event,
                 mask_phone(phone) if phone else "-", mask_email(email) if email else "-",
                 target_user_no or "-", dry_run, detail or "-")
