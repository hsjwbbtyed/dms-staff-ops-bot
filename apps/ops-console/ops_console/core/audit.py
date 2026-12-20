"""操作审计：所有写操作（界面点的、机器人发的、脚本跑的）都落一条记录。
这是「壳」的价值之一：DMS 本身分不清是人还是机器人操作的，壳可以。"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import List

DB_PATH = os.environ.get("CONSOLE_AUDIT_DB", str(Path(__file__).resolve().parents[1] / "data" / "audit.db"))
_lock = threading.Lock()


def _conn():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.execute("""CREATE TABLE IF NOT EXISTS audit(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, operator TEXT, source TEXT,
        action TEXT, targets TEXT, detail TEXT, result TEXT)""")
    return c


def write(operator: str, source: str, action: str, targets: List[str], detail: dict, result: dict):
    with _lock, _conn() as c:
        c.execute("INSERT INTO audit(ts,operator,source,action,targets,detail,result) VALUES(?,?,?,?,?,?,?)",
                  (time.strftime("%Y-%m-%d %H:%M:%S"), operator, source, action,
                   json.dumps(targets, ensure_ascii=False), json.dumps(detail, ensure_ascii=False),
                   json.dumps(result, ensure_ascii=False)))


def recent(limit: int = 100):
    with _lock, _conn() as c:
        rows = c.execute("SELECT id,ts,operator,source,action,targets,detail,result FROM audit "
                         "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    keys = ["id", "ts", "operator", "source", "action", "targets", "detail", "result"]
    out = []
    for r in rows:
        d = dict(zip(keys, r))
        for k in ("targets", "detail", "result"):
            d[k] = json.loads(d[k])
        out.append(d)
    return out
