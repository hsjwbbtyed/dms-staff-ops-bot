"""课程目录：分类、标签、课程列表/详情（按用户和语言组装）、学习汇总、学习记录。"""
from __future__ import annotations

from ..db import DB, names
from ..i18n import FALLBACK, KIND_LABEL, STATUS_LABEL, pick
from ..storage import Storage
from .progress import DONE, TODO, ProgressService


class Catalog:
    def __init__(self, db: DB, storage: Storage, progress: ProgressService):
        self.db, self.storage, self.progress = db, storage, progress

    # ---------- 可配置项 ----------
    def categories(self, lang: str, include_inactive: bool = False) -> list[dict]:
        rows = self.db.q("SELECT * FROM categories " + ("" if include_inactive else "WHERE active=1 ") + "ORDER BY sort, id")
        return [{"id": r["id"], "code": r["code"], "name": pick(names(r["name_json"]), lang), "names": names(r["name_json"]),
                 "sort": r["sort"], "active": bool(r["active"])} for r in rows]

    def tags(self, lang: str, include_inactive: bool = False) -> list[dict]:
        rows = self.db.q("SELECT * FROM tags " + ("" if include_inactive else "WHERE active=1 ") + "ORDER BY sort, id")
        return [{"id": r["id"], "code": r["code"], "name": pick(names(r["name_json"]), lang), "names": names(r["name_json"]),
                 "sort": r["sort"], "active": bool(r["active"])} for r in rows]

    # ---------- 课程 ----------
    def _i18n(self, course_id: int, lang: str):
        rows = {r["lang"]: r for r in self.db.q("SELECT * FROM course_i18n WHERE course_id=?", (course_id,))}
        for lg in [lang, *FALLBACK]:
            if lg in rows:
                return rows[lg]
        return None

    def _tags_of(self, course_id: int, lang: str) -> list[dict]:
        rows = self.db.q("""SELECT t.* FROM tags t JOIN course_tags ct ON ct.tag_id=t.id
                            WHERE ct.course_id=? AND t.active=1 ORDER BY t.sort, t.id""", (course_id,))
        return [{"id": r["id"], "code": r["code"], "name": pick(names(r["name_json"]), lang)} for r in rows]

    def _item(self, c, user: str, lang: str, number: int) -> dict | None:
        tr = self._i18n(c["id"], lang)
        if tr is None:
            return None
        cat = self.db.one("SELECT * FROM categories WHERE id=?", (c["category_id"],))
        st = self.progress.state(user, c["id"])
        return {
            "id": c["id"], "code": c["code"], "number": number, "kind": c["kind"],
            "kind_label": KIND_LABEL[c["kind"]][lang] if lang in KIND_LABEL[c["kind"]] else KIND_LABEL[c["kind"]]["zh"],
            "title": tr["title"], "summary": tr["summary"], "source": tr["source"],
            "lang_used": tr["lang"], "machine_translated": bool(tr["machine_translated"]),
            "category": {"id": cat["id"], "code": cat["code"], "name": pick(names(cat["name_json"]), lang)} if cat else None,
            "tags": self._tags_of(c["id"], lang), "required": bool(c["required"]), "is_new": bool(c["is_new"]),
            "version": c["version"], "published_at": c["published_at"], "est_minutes": c["est_minutes"],
            "cover_url": self.storage.url(c["cover_key"]) if c["cover_key"] else None,     # 未上传封面 = 留空
            "status": st["status"], "status_label": STATUS_LABEL[st["status"]].get(lang, STATUS_LABEL[st["status"]]["zh"]),
            "progress": st["progress"], "minutes": round(st["seconds"] / 60), "completed_at": st["completed_at"],
            "last_at": st["last_at"],
        }

    def list(self, user: str, lang: str, category: str | None = None, tag: str | None = None,
             status: str | None = None, q: str | None = None, required_only: bool = False) -> list[dict]:
        rows = self.db.q("SELECT * FROM courses WHERE active=1 ORDER BY sort, id")
        out = []
        for n, c in enumerate(rows, 1):
            it = self._item(c, user, lang, n)
            if it is None:
                continue
            if category and (not it["category"] or it["category"]["code"] != category):
                continue
            if tag and tag not in {t["code"] for t in it["tags"]}:
                continue
            if status and it["status"] != status:
                continue
            if required_only and not it["required"]:
                continue
            if q and q.lower() not in (it["title"] + " " + it["summary"]).lower():
                continue
            out.append(it)
        return out

    def course_row(self, course_id: int):
        return self.db.one("SELECT * FROM courses WHERE id=? AND active=1", (course_id,))

    def media(self, course_id: int, lang: str) -> dict:
        """播放所需信息。视频优先 HLS（分片），没有就用 MP4（需 faststart，S3 预签名地址支持 Range 边下边播）。"""
        c, tr = self.course_row(course_id), self._i18n(course_id, lang)
        if c is None or tr is None:
            return {}
        m = {"kind": c["kind"], "lang": tr["lang"], "duration_s": tr["duration_s"], "pages": tr["pages"]}
        key = tr["asset_key"] or ""
        if c["kind"] == "video":
            if key.endswith(".m3u8"):
                m["hls_url"] = (f"/api/v1/media/hls/{course_id}/{tr['lang']}/{key.rsplit('/', 1)[-1]}"
                                if self.storage.signs_segments else self.storage.url(key))
            elif key:
                m["mp4_url"] = self.storage.url(key)
        elif c["kind"] == "pdf" and key:
            m["pdf_url"] = self.storage.url(key)
        elif c["kind"] == "link":
            m["external_url"] = tr["external_url"]
            m["site"] = (tr["external_url"] or "").split("//")[-1].split("/")[0].removeprefix("www.")
        return m

    def detail(self, user: str, course_id: int, lang: str) -> dict | None:
        c = self.course_row(course_id)
        if c is None:
            return None
        number = [r["id"] for r in self.db.q("SELECT id FROM courses WHERE active=1 ORDER BY sort, id")].index(course_id) + 1
        it = self._item(c, user, lang, number)
        if it is None:
            return None
        it["media"] = self.media(course_id, lang)
        st = self.progress.state(user, course_id)
        it["resume"] = {"watched": st["watched"], "pages_seen": st["pages_seen"]} if st.get("watched") is not None else {}
        return it

    # ---------- 汇总 / 记录 ----------
    def summary(self, user: str, lang: str) -> dict:
        items = self.list(user, lang)
        req = [i for i in items if i["required"]]
        done = sum(i["status"] == DONE for i in items)
        rdone = sum(i["status"] == DONE for i in req)
        return {"overall": {"done": done, "total": len(items), "pct": (100 * done // len(items)) if items else 0},
                "required": {"done": rdone, "total": len(req), "remaining": len(req) - rdone}}

    def records(self, user: str, lang: str) -> list[dict]:
        """学习记录（图 6）：全部课程 + 每门的状态、累计时长、完成时间。下载记录不在这里返回。"""
        return [{k: i[k] for k in ("id", "number", "title", "kind", "kind_label", "version", "required", "status",
                                   "status_label", "progress", "minutes", "completed_at", "last_at")}
                for i in self.list(user, lang)]

    @staticmethod
    def status_options(lang: str) -> list[dict]:
        return [{"code": k, "name": v.get(lang, v["zh"])} for k, v in STATUS_LABEL.items()]

    def empty_status(self) -> str:
        return TODO
