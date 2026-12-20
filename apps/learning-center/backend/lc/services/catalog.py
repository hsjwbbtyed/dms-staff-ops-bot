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
        """两级分类树：[{大类..., children: [子类...]}]。"""
        rows = self.db.q("SELECT * FROM categories " + ("" if include_inactive else "WHERE active=1 ") + "ORDER BY sort, id")
        node = lambda r: {"id": r["id"], "code": r["code"], "name": pick(names(r["name_json"]), lang),
                          "names": names(r["name_json"]), "sort": r["sort"], "active": bool(r["active"]),
                          "parent_id": r["parent_id"]}
        tops = [dict(node(r), children=[]) for r in rows if not r["parent_id"]]
        by_id = {t["id"]: t for t in tops}
        for r in rows:
            if r["parent_id"] in by_id:
                by_id[r["parent_id"]]["children"].append(node(r))
        return tops

    def category_path(self, category_id: int | None, lang: str) -> dict | None:
        c = self.db.one("SELECT * FROM categories WHERE id=?", (category_id,)) if category_id else None
        if c is None:
            return None
        p = self.db.one("SELECT * FROM categories WHERE id=?", (c["parent_id"],)) if c["parent_id"] else None
        out = {"id": c["id"], "code": c["code"], "name": pick(names(c["name_json"]), lang), "parent": None}
        if p:
            out["parent"] = {"id": p["id"], "code": p["code"], "name": pick(names(p["name_json"]), lang)}
        return out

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
        cat = self.category_path(c["category_id"], lang)
        st = self.progress.state(user, c["id"])
        return {
            "id": c["id"], "code": c["code"], "number": number, "kind": c["kind"],
            "kind_label": KIND_LABEL[c["kind"]][lang] if lang in KIND_LABEL[c["kind"]] else KIND_LABEL[c["kind"]]["zh"],
            "title": tr["title"], "summary": tr["summary"], "source": tr["source"],
            "lang_used": tr["lang"], "machine_translated": bool(tr["machine_translated"]),
            "category": cat, "audience": c["audience"], "downloadable": bool(c["downloadable"]),
            "tags": self._tags_of(c["id"], lang), "required": bool(c["required"]), "is_new": bool(c["is_new"]),
            "version": c["version"], "published_at": c["published_at"], "est_minutes": c["est_minutes"],
            "cover_url": self.storage.url(c["cover_key"]) if c["cover_key"] else None,     # 未上传封面 = 留空
            "status": st["status"], "status_label": STATUS_LABEL[st["status"]].get(lang, STATUS_LABEL[st["status"]]["zh"]),
            "progress": st["progress"], "minutes": round(st["seconds"] / 60), "completed_at": st["completed_at"],
            "last_at": st["last_at"],
        }

    @staticmethod
    def _visible_sql(role: str) -> tuple[str, tuple]:
        """学员只看到：未删除、已上架、受众是自己（DSP / 司机）或全部的课程。"""
        return "active=1 AND published=1 AND audience IN (?, 'all')", (role,)

    def list(self, user: str, lang: str, category: str | None = None, tag: str | None = None,
             status: str | None = None, q: str | None = None, required_only: bool = False, role: str = "dsp") -> list[dict]:
        w, a = self._visible_sql(role)
        rows = self.db.q(f"SELECT * FROM courses WHERE {w} ORDER BY sort, id", a)
        out = []
        for n, c in enumerate(rows, 1):
            it = self._item(c, user, lang, n)
            if it is None:
                continue
            cat = it["category"] or {}
            if category and category not in (cat.get("code"), (cat.get("parent") or {}).get("code")):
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

    def course_row(self, course_id: int, role: str | None = None):
        if role is None:                                   # 后台 / 内部使用：不看上架与受众
            return self.db.one("SELECT * FROM courses WHERE id=? AND active=1", (course_id,))
        w, a = self._visible_sql(role)
        return self.db.one(f"SELECT * FROM courses WHERE id=? AND {w}", (course_id, *a))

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

    def detail(self, user: str, course_id: int, lang: str, role: str = "dsp") -> dict | None:
        c = self.course_row(course_id, role)
        if c is None:
            return None
        w, a = self._visible_sql(role)
        number = [r["id"] for r in self.db.q(f"SELECT id FROM courses WHERE {w} ORDER BY sort, id", a)].index(course_id) + 1
        it = self._item(c, user, lang, number)
        if it is None:
            return None
        it["media"] = self.media(course_id, lang)
        st = self.progress.state(user, course_id)
        it["resume"] = {"watched": st["watched"], "pages_seen": st["pages_seen"]} if st.get("watched") is not None else {}
        return it

    # ---------- 汇总 / 记录 ----------
    def summary(self, user: str, lang: str, role: str = "dsp") -> dict:
        items = self.list(user, lang, role=role)
        req = [i for i in items if i["required"]]
        done = sum(i["status"] == DONE for i in items)
        rdone = sum(i["status"] == DONE for i in req)
        return {"overall": {"done": done, "total": len(items), "pct": (100 * done // len(items)) if items else 0},
                "required": {"done": rdone, "total": len(req), "remaining": len(req) - rdone}}

    def records(self, user: str, lang: str, role: str = "dsp") -> list[dict]:
        """学习记录（图 6）：全部课程 + 每门的状态、累计时长、完成时间。下载记录不在这里返回。"""
        return [{k: i[k] for k in ("id", "number", "title", "kind", "kind_label", "version", "required", "status",
                                   "status_label", "progress", "minutes", "completed_at", "last_at")}
                for i in self.list(user, lang, role=role)]

    @staticmethod
    def status_options(lang: str) -> list[dict]:
        return [{"code": k, "name": v.get(lang, v["zh"])} for k, v in STATUS_LABEL.items()]

    def empty_status(self) -> str:
        return TODO
