"""The groups the bot is in right now = the groups where anyone may @ it (for the features that are open to everyone).

Kept up to date from Lark's join / leave / disband events and re-checked against the real list of groups at start-up
(a removal that happened while the bot was offline would otherwise leave a stale entry). Persisted in the same SQLite
file as the audit trail, so a restart does not forget a group.
"""
from __future__ import annotations

import sqlite3
import threading

from ..timeutil import stamps


class ChatRegistry:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._conn.execute("CREATE TABLE IF NOT EXISTS open_chats "
                           "(chat_id TEXT PRIMARY KEY, name TEXT, active INTEGER NOT NULL, changed_at TEXT)")
        self._conn.execute("CREATE TABLE IF NOT EXISTS owner_dms (chat_id TEXT PRIMARY KEY)")
        self._conn.commit()

    def owner_dms(self) -> set[str]:
        """Chat ids of the owner's private chat with the bot, remembered across restarts."""
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT chat_id FROM owner_dms")}

    def add_owner_dm(self, chat_id: str) -> None:
        if not chat_id:
            return
        with self._lock:
            self._conn.execute("INSERT OR IGNORE INTO owner_dms (chat_id) VALUES (?)", (chat_id,))
            self._conn.commit()

    def _set(self, chat_id: str, name: str, active: bool) -> bool:
        """True if this changed anything."""
        with self._lock:
            row = self._conn.execute("SELECT active FROM open_chats WHERE chat_id=?", (chat_id,)).fetchone()
            if row is not None and bool(row[0]) == active:
                if active and name:
                    self._conn.execute("UPDATE open_chats SET name=? WHERE chat_id=?", (name, chat_id))
                    self._conn.commit()
                return False
            if row is None:
                self._conn.execute("INSERT INTO open_chats (chat_id,name,active,changed_at) VALUES (?,?,?,?)",
                                   (chat_id, name, int(active), stamps()["et"]))
            else:
                self._conn.execute("UPDATE open_chats SET active=?, changed_at=?, name=CASE WHEN ?<>'' THEN ? ELSE name END "
                                   "WHERE chat_id=?", (int(active), stamps()["et"], name, name, chat_id))
            self._conn.commit()
            return True

    def add(self, chat_id: str, name: str = "") -> bool:
        return bool(chat_id) and self._set(chat_id, name, True)

    def remove(self, chat_id: str) -> bool:
        return bool(chat_id) and self._set(chat_id, "", False)

    def is_open(self, chat_id: str) -> bool:
        if not chat_id:
            return False
        with self._lock:
            row = self._conn.execute("SELECT active FROM open_chats WHERE chat_id=?", (chat_id,)).fetchone()
        return bool(row and row[0])

    def active_ids(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT chat_id FROM open_chats WHERE active=1")}

    def reconcile(self, current: dict[str, str]) -> tuple[set[str], set[str]]:
        """Make the registry match the groups the bot is really in -> (added, removed)."""
        had = self.active_ids()
        added = {c for c in current if self.add(c, current[c])}
        removed = {c for c in had - set(current) if self.remove(c)}
        return added, removed
