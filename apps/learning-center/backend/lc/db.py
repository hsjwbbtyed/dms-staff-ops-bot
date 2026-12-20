"""SQLite 存储。表结构按「后台可配置」设计：分类、标签、课程、多语言内容、学习记录、下载记录（仅后台）。"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, name_json TEXT NOT NULL,
  sort INTEGER DEFAULT 0, active INTEGER DEFAULT 1, parent_id INTEGER REFERENCES categories(id));
CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, name_json TEXT NOT NULL,
  sort INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS courses (
  id INTEGER PRIMARY KEY, code TEXT UNIQUE NOT NULL, category_id INTEGER REFERENCES categories(id),
  kind TEXT NOT NULL CHECK (kind IN ('video','pdf','link')),
  required INTEGER DEFAULT 0, is_new INTEGER DEFAULT 0, version TEXT DEFAULT 'v1',
  published_at TEXT, cover_key TEXT, est_minutes INTEGER DEFAULT 0,
  audience TEXT DEFAULT 'all', sort INTEGER DEFAULT 0, active INTEGER DEFAULT 1,
  published INTEGER DEFAULT 0, downloadable INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS course_i18n (
  course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE, lang TEXT NOT NULL,
  title TEXT NOT NULL, summary TEXT DEFAULT '', source TEXT DEFAULT '',
  asset_key TEXT, external_url TEXT, duration_s INTEGER, pages INTEGER,
  machine_translated INTEGER DEFAULT 0, processing TEXT DEFAULT '', PRIMARY KEY (course_id, lang));
CREATE TABLE IF NOT EXISTS media_jobs (
  src_key TEXT PRIMARY KEY, kind TEXT, status TEXT, result_key TEXT, duration_s INTEGER, pages INTEGER,
  error TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS course_tags (
  course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
  tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE, PRIMARY KEY (course_id, tag_id));
CREATE TABLE IF NOT EXISTS records (
  user_id TEXT NOT NULL, course_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'todo',
  progress REAL DEFAULT 0, watched TEXT DEFAULT '', pages_seen TEXT DEFAULT '',
  seconds INTEGER DEFAULT 0, started_at TEXT, completed_at TEXT, first_completed_at TEXT,
  last_at TEXT, attempts INTEGER DEFAULT 1, self_reported INTEGER DEFAULT 0,
  PRIMARY KEY (user_id, course_id));
CREATE TABLE IF NOT EXISTS downloads (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, course_id INTEGER NOT NULL, lang TEXT, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, course_id INTEGER NOT NULL,
  type TEXT NOT NULL, payload TEXT, ts TEXT NOT NULL);
"""


class DB:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self._migrate()

    def _migrate(self):
        """给旧库补新列（SQLite 只支持 ADD COLUMN）。"""
        want = {"categories": [("parent_id", "INTEGER")],
                "courses": [("published", "INTEGER DEFAULT 0"), ("downloadable", "INTEGER DEFAULT 0"),
                            ("created_at", "TEXT"), ("updated_at", "TEXT")],
                "course_i18n": [("processing", "TEXT DEFAULT ''")]}
        for table, cols in want.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for name, typ in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
        self.conn.commit()

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, args=()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args=()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid


def names(row_json: str) -> dict:
    return json.loads(row_json or "{}")
