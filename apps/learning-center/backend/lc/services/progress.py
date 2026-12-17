"""学习状态自动判定：待学习 → 学习中 → 已完成。

规则（可在 config 调整）：
- 视频：按 10 秒一段记录「真正播放过」的段（拖进度条跳过的不算），覆盖率 ≥ 90% → 已完成。
- PDF ：记录看过的页，所有页都看过 → 已完成。
- 外部链接：打开即「学习中」；外站无法回传进度，由学员点「我已学完」→ 已完成（标记为自报）。
- 任意内容第一次打开 → 学习中。已完成后不会因为再次观看而倒退；「重新学习」会清空进度、回到学习中。
学习时长：前端在内容可见/视频播放时每 15 秒发一次心跳，每次最多计 60 秒。
"""
from __future__ import annotations

import datetime
import json

from ..config import Settings
from ..db import DB

TODO, DOING, DONE = "todo", "in_progress", "done"


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------- 纯函数：方便单测 ----------------
def merge_ints(stored: str, new) -> set[int]:
    have = {int(x) for x in stored.split(",") if x != ""} if stored else set()
    return have | {int(x) for x in (new or []) if int(x) >= 0}


def dump_ints(s: set[int]) -> str:
    return ",".join(str(x) for x in sorted(s))


def video_progress(buckets: set[int], duration_s: int | None, bucket_s: int) -> float:
    if not duration_s or duration_s <= 0:
        return 0.0
    total = max(1, -(-int(duration_s) // bucket_s))          # 向上取整
    return min(1.0, len({b for b in buckets if b < total}) / total)


def pdf_progress(pages_seen: set[int], pages: int | None) -> float:
    if not pages or pages <= 0:
        return 0.0
    return min(1.0, len({p for p in pages_seen if 1 <= p <= pages}) / pages)


def next_status(current: str, kind: str, progress: float, ratio: float, mark_done: bool = False) -> str:
    if current == DONE:
        return DONE
    if kind == "video" and progress >= ratio:
        return DONE
    if kind == "pdf" and progress >= 1.0:
        return DONE
    if kind == "link" and mark_done:
        return DONE
    return DOING


# ---------------- 记录读写 ----------------
class ProgressService:
    def __init__(self, db: DB, s: Settings):
        self.db, self.s = db, s

    def record(self, user: str, course_id: int):
        return self.db.one("SELECT * FROM records WHERE user_id=? AND course_id=?", (user, course_id))

    def _ensure(self, user: str, course_id: int):
        r = self.record(user, course_id)
        if r is None:
            t = now()
            self.db.x("INSERT INTO records(user_id,course_id,status,started_at,last_at) VALUES(?,?,?,?,?)",
                      (user, course_id, DOING, t, t))
            r = self.record(user, course_id)
        return r

    def handle(self, user: str, course: dict, media: dict, ev: dict) -> dict:
        """处理一个学习事件，返回最新的 {status, progress, seconds}。"""
        etype = ev.get("type")
        cid, kind = course["id"], course["kind"]
        self.db.x("INSERT INTO events(user_id,course_id,type,payload,ts) VALUES(?,?,?,?,?)",
                  (user, cid, etype, json.dumps(ev, ensure_ascii=False)[:2000], now()))
        if etype == "restart":
            self._ensure(user, cid)
            self.db.x("""UPDATE records SET status=?, progress=0, watched='', pages_seen='', completed_at=NULL,
                         self_reported=0, attempts=attempts+1, last_at=? WHERE user_id=? AND course_id=?""",
                      (DOING, now(), user, cid))
            return self.state(user, cid)

        r = self._ensure(user, cid)
        watched, pages_seen = r["watched"], r["pages_seen"]
        progress, mark = r["progress"], False
        delta = max(0, min(int(ev.get("delta_s") or 0), self.s.heartbeat_cap_s))

        if etype == "video_progress" and kind == "video":
            ws = merge_ints(watched, ev.get("buckets"))
            watched = dump_ints(ws)
            progress = video_progress(ws, media.get("duration_s") or ev.get("duration_s"), self.s.video_bucket_s)
        elif etype == "pdf_page" and kind == "pdf":
            ps = merge_ints(pages_seen, [ev.get("page")] if ev.get("page") else ev.get("pages_seen"))
            pages_seen = dump_ints(ps)
            progress = pdf_progress(ps, media.get("pages") or ev.get("pages"))
        elif etype == "mark_done" and kind == "link":
            mark, progress = True, 1.0
        # open / heartbeat / link_open：只更新时长与状态

        status = next_status(r["status"], kind, progress, self.s.video_done_ratio, mark)
        t = now()
        done_now = status == DONE and r["status"] != DONE
        self.db.x("""UPDATE records SET status=?, progress=?, watched=?, pages_seen=?, seconds=seconds+?, last_at=?,
                     completed_at=CASE WHEN ? THEN ? ELSE completed_at END,
                     first_completed_at=COALESCE(first_completed_at, CASE WHEN ? THEN ? END),
                     self_reported=CASE WHEN ? THEN 1 ELSE self_reported END
                     WHERE user_id=? AND course_id=?""",
                  (status, max(progress, r["progress"]) if r["status"] == DONE else progress, watched, pages_seen,
                   delta, t, done_now, t, done_now, t, mark and done_now, user, cid))
        return self.state(user, cid)

    def state(self, user: str, cid: int) -> dict:
        r = self.record(user, cid)
        if r is None:
            return {"status": TODO, "progress": 0.0, "seconds": 0, "completed_at": None, "last_at": None}
        return {"status": r["status"], "progress": round(r["progress"], 4), "seconds": r["seconds"],
                "completed_at": r["completed_at"], "last_at": r["last_at"], "self_reported": bool(r["self_reported"]),
                "watched": r["watched"], "pages_seen": r["pages_seen"]}
