"""What the bot sent (so 撤回消息 can delete it) and who asked for it. Kept 7 days; only ids, never message text."""
from __future__ import annotations

import sqlite3
import threading
import time

KEEP_S = 7 * 86400


class SentLog:
    def __init__(self, path: str):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("CREATE TABLE IF NOT EXISTS sent_msgs (message_id TEXT PRIMARY KEY, chat_id TEXT, "
                               "ts REAL, reply_to TEXT)")
            self._conn.execute("CREATE TABLE IF NOT EXISTS inbound_msgs (message_id TEXT PRIMARY KEY, open_id TEXT, ts REAL)")
            self._conn.commit()

    def record_sent(self, message_id: str, chat_id: str, reply_to: str = "") -> None:
        if not (message_id and chat_id):
            return
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO sent_msgs VALUES (?,?,?,?)", (message_id, chat_id, time.time(), reply_to or ""))
            cut = time.time() - KEEP_S
            self._conn.execute("DELETE FROM sent_msgs WHERE ts < ?", (cut,))
            self._conn.execute("DELETE FROM inbound_msgs WHERE ts < ?", (cut,))
            self._conn.commit()

    def record_inbound(self, message_id: str, open_id: str) -> None:
        if message_id and open_id:
            with self._lock:
                self._conn.execute("INSERT OR REPLACE INTO inbound_msgs VALUES (?,?,?)", (message_id, open_id, time.time()))
                self._conn.commit()

    def get(self, message_id: str) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT message_id, chat_id, ts, reply_to FROM sent_msgs WHERE message_id=?", (message_id,)).fetchone()
        return dict(zip(("message_id", "chat_id", "ts", "reply_to"), r)) if r else None

    def recent(self, chat_id: str, since: float, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT message_id, chat_id, ts, reply_to FROM sent_msgs WHERE chat_id=? AND ts>=? "
                                      "ORDER BY ts DESC, rowid DESC LIMIT ?", (chat_id, since, limit)).fetchall()
        return [dict(zip(("message_id", "chat_id", "ts", "reply_to"), r)) for r in rows]

    def asker(self, message_id: str) -> str:
        """open_id of the person whose message `message_id` was ('' = unknown)."""
        with self._lock:
            r = self._conn.execute("SELECT open_id FROM inbound_msgs WHERE message_id=?", (message_id,)).fetchone()
        return r[0] if r else ""

    def forget(self, message_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM sent_msgs WHERE message_id=?", (message_id,))
            self._conn.commit()
