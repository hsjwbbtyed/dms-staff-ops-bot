"""后台管理接口（DSP 系统「学习中心 › 内容管理」用）：课程增删改、上下架、上传；分类（两级）和标签；
只在后台可见的下载记录、学习记录。TODO：管理员鉴权（接 DSP 登录前不要对外开放）。"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..i18n import norm

r = APIRouter(prefix="/api/v1/admin", tags=["后台"])


class LabelIn(BaseModel):
    code: str
    names: dict            # {"zh": "...", "en": "...", "es": "..."}
    sort: int = 0
    active: bool = True
    parent_id: int | None = None   # 仅分类：子类填所属大类的 id，大类留空


def _ctx(request: Request):
    return request.app.state.ctx


def _check_parent(db, parent_id, self_id):
    if parent_id is None:
        return
    p = db.one("SELECT parent_id FROM categories WHERE id=?", (parent_id,))
    if p is None or parent_id == self_id:
        raise HTTPException(400, "上级分类不存在")
    if p["parent_id"]:
        raise HTTPException(400, "只支持两级：上级必须是大类")


def _crud(table: str):
    def create(request: Request, body: LabelIn):
        db = _ctx(request).db
        if not body.code.strip() or not body.names.get("zh"):
            raise HTTPException(400, "code 和中文名必填")
        if db.one(f"SELECT 1 FROM {table} WHERE code=?", (body.code,)):
            raise HTTPException(400, "code 已存在")
        if table == "categories":
            _check_parent(db, body.parent_id, None)
            return {"id": db.x("INSERT INTO categories(code,name_json,sort,active,parent_id) VALUES(?,?,?,?,?)",
                               (body.code.strip(), json.dumps(body.names, ensure_ascii=False), body.sort,
                                int(body.active), body.parent_id))}
        return {"id": db.x(f"INSERT INTO {table}(code,name_json,sort,active) VALUES(?,?,?,?)",
                           (body.code.strip(), json.dumps(body.names, ensure_ascii=False), body.sort, int(body.active)))}

    def update(request: Request, item_id: int, body: LabelIn):
        db = _ctx(request).db
        if not db.one(f"SELECT 1 FROM {table} WHERE id=?", (item_id,)):
            raise HTTPException(404, "不存在")
        if table == "categories":
            _check_parent(db, body.parent_id, item_id)
            db.x("UPDATE categories SET code=?, name_json=?, sort=?, active=?, parent_id=? WHERE id=?",
                 (body.code.strip(), json.dumps(body.names, ensure_ascii=False), body.sort, int(body.active),
                  body.parent_id, item_id))
            return {"ok": True}
        db.x(f"UPDATE {table} SET code=?, name_json=?, sort=?, active=? WHERE id=?",
             (body.code.strip(), json.dumps(body.names, ensure_ascii=False), body.sort, int(body.active), item_id))
        return {"ok": True}

    def delete(request: Request, item_id: int):
        db = _ctx(request).db
        if table == "categories" and db.one("SELECT 1 FROM courses WHERE category_id=? AND active=1", (item_id,)):
            raise HTTPException(400, "该分类下还有课程，请先移走课程或停用分类")
        if table == "categories" and db.one("SELECT 1 FROM categories WHERE parent_id=?", (item_id,)):
            raise HTTPException(400, "该大类下还有子类，请先删除或移走子类")
        if table == "tags":
            db.x("DELETE FROM course_tags WHERE tag_id=?", (item_id,))
        db.x(f"DELETE FROM {table} WHERE id=?", (item_id,))
        return {"ok": True}

    return create, update, delete


for _t, _p in (("categories", "categories"), ("tags", "tags")):
    _c, _u, _d = _crud(_t)
    r.post(f"/{_p}")(_c)
    r.put(f"/{_p}/{{item_id}}")(_u)
    r.delete(f"/{_p}/{{item_id}}")(_d)


@r.get("/categories")
def list_categories(request: Request, lang: str = "zh"):
    return _ctx(request).catalog.categories(norm(lang), include_inactive=True)


@r.get("/tags")
def list_tags(request: Request, lang: str = "zh"):
    return _ctx(request).catalog.tags(norm(lang), include_inactive=True)


@r.get("/downloads")
def downloads(request: Request, user: str | None = None, limit: int = 200):
    db = _ctx(request).db
    sql, args = "SELECT * FROM downloads", []
    if user:
        sql, args = sql + " WHERE user_id=?", [user]
    return [dict(x) for x in db.q(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))]


@r.get("/records")
def all_records(request: Request, user: str | None = None, limit: int = 500):
    db = _ctx(request).db
    sql, args = "SELECT user_id,course_id,status,progress,seconds,started_at,completed_at,first_completed_at,last_at,attempts,self_reported FROM records", []
    if user:
        sql, args = sql + " WHERE user_id=?", [user]
    return [dict(x) for x in db.q(sql + " ORDER BY last_at DESC LIMIT ?", (*args, limit))]


# ======================= 课程（内容管理） =======================
from fastapi import Body  # noqa: E402

from ..services.media import MediaError  # noqa: E402
from ..services.progress import now  # noqa: E402

KINDS = ("video", "pdf", "link")
AUDIENCES = ("dsp", "driver", "all")


class I18nIn(BaseModel):
    title: str = ""
    summary: str = ""
    source: str = ""
    asset_key: str | None = None        # 上传完成后得到的 key（PDF / 视频）
    external_url: str | None = None     # 链接类
    duration_s: int | None = None
    pages: int | None = None
    machine_translated: bool = False


class CourseIn(BaseModel):
    category_id: int
    kind: str
    sort: int = 0
    required: bool = False
    downloadable: bool = False
    is_new: bool = False
    audience: str = "all"
    version: str = "v1"
    est_minutes: int = 0
    cover_key: str | None = None        # 封面非必填
    tag_ids: list[int] = []
    i18n: dict[str, I18nIn]             # {"zh": {...}, "en": {...}, "es": {...}}，中文必填


def _validate(db, b: CourseIn) -> None:
    if b.kind not in KINDS:
        raise HTTPException(400, "类型只能是 视频 / PDF / 链接")
    if b.audience not in AUDIENCES:
        raise HTTPException(400, "受众只能是 DSP / 司机 / 全部")
    if not db.one("SELECT 1 FROM categories WHERE id=?", (b.category_id,)):
        raise HTTPException(400, "分类不存在")
    zh = b.i18n.get("zh")
    if zh is None or not zh.title.strip():
        raise HTTPException(400, "中文标题必填")
    for lang, tr in b.i18n.items():
        if lang not in ("zh", "en", "es"):
            raise HTTPException(400, f"不支持的语言 {lang}")
        if not tr.title.strip():
            continue                                    # 没填标题 = 不提供该语言
        if len(tr.title) > 100 or len(tr.summary) > 200:
            raise HTTPException(400, "标题最多 100 字，简介最多 200 字")
        if b.kind == "link":
            if not (tr.external_url or "").startswith(("http://", "https://")):
                raise HTTPException(400, f"[{lang}] 请填写以 http(s):// 开头的链接")
        else:
            key = (tr.asset_key or "").lower()
            ok = key.endswith(".pdf") if b.kind == "pdf" else key.endswith((".m3u8", ".mp4", ".mov", ".m4v", ".webm", ".mkv"))
            if lang == "zh" and not key:
                raise HTTPException(400, "请上传资料文件")
            if key and not ok:
                raise HTTPException(400, "图文类只支持 PDF" if b.kind == "pdf" else "资料文件不是视频")
    for t in b.tag_ids:
        if not db.one("SELECT 1 FROM tags WHERE id=?", (t,)):
            raise HTTPException(400, "标签不存在")


def _save(ctx, b: CourseIn, course_id: int | None) -> int:
    db, t = ctx.db, now()
    _validate(db, b)
    fields = (b.category_id, b.kind, b.sort, int(b.required), int(b.downloadable), int(b.is_new), b.audience,
              b.version, b.est_minutes, b.cover_key)
    if course_id is None:
        course_id = db.x("""INSERT INTO courses(code,category_id,kind,sort,required,downloadable,is_new,audience,version,
                            est_minutes,cover_key,published,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?)""",
                         (f"c-{uuid_hex()}", *fields, t, t))
    else:
        db.x("""UPDATE courses SET category_id=?,kind=?,sort=?,required=?,downloadable=?,is_new=?,audience=?,version=?,
                est_minutes=?,cover_key=?,updated_at=? WHERE id=?""", (*fields, t, course_id))
        db.x("DELETE FROM course_i18n WHERE course_id=?", (course_id,))
        db.x("DELETE FROM course_tags WHERE course_id=?", (course_id,))
    for lang, tr in b.i18n.items():
        if not tr.title.strip():
            continue
        key, processing = ctx.media.resolve(tr.asset_key) if b.kind == "video" else (tr.asset_key, "")
        db.x("""INSERT INTO course_i18n(course_id,lang,title,summary,source,asset_key,external_url,duration_s,pages,
                machine_translated,processing) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
             (course_id, lang, tr.title.strip(), tr.summary.strip(), tr.source.strip(),
              key if b.kind != "link" else None, tr.external_url if b.kind == "link" else None,
              tr.duration_s, tr.pages, int(tr.machine_translated), processing))
    for tid in dict.fromkeys(b.tag_ids):
        db.x("INSERT INTO course_tags VALUES(?,?)", (course_id, tid))
    return course_id


def uuid_hex() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


def _row(ctx, c, lang="zh") -> dict:
    tr = ctx.catalog._i18n(c["id"], lang)
    cat = ctx.catalog.category_path(c["category_id"], lang)
    langs = [r["lang"] for r in ctx.db.q("SELECT lang FROM course_i18n WHERE course_id=? ORDER BY lang", (c["id"],))]
    return {"id": c["id"], "title": tr["title"] if tr else "(无标题)", "kind": c["kind"], "required": bool(c["required"]),
            "downloadable": bool(c["downloadable"]), "published": bool(c["published"]), "audience": c["audience"],
            "category": cat, "category_label": (f"{cat['parent']['name']} / {cat['name']}" if cat and cat["parent"] else (cat or {}).get("name", "")),
            "sort": c["sort"], "langs": langs, "processing": (tr["processing"] if tr else "") or "",
            "created_at": c["created_at"], "updated_at": c["updated_at"]}


@r.get("/courses")
def admin_courses(request: Request, q: str = "", category_id: int | None = None, kind: str = "",
                  page: int = 1, size: int = 20, lang: str = "zh"):
    ctx = _ctx(request)
    where, args = ["c.active=1"], []
    if kind:
        where.append("c.kind=?"); args.append(kind)
    if category_id:
        where.append("(c.category_id=? OR c.category_id IN (SELECT id FROM categories WHERE parent_id=?))")
        args += [category_id, category_id]
    if q.strip():
        where.append("EXISTS (SELECT 1 FROM course_i18n i WHERE i.course_id=c.id AND i.title LIKE ?)")
        args.append(f"%{q.strip()}%")
    sql = " WHERE " + " AND ".join(where)
    total = ctx.db.one("SELECT COUNT(*) n FROM courses c" + sql, args)["n"]
    size = max(1, min(size, 100))
    rows = ctx.db.q(f"SELECT c.* FROM courses c{sql} ORDER BY c.created_at DESC, c.id DESC LIMIT ? OFFSET ?",
                    (*args, size, (max(page, 1) - 1) * size))
    return {"total": total, "page": page, "size": size, "items": [_row(ctx, c, norm(lang)) for c in rows]}


@r.get("/courses/{course_id}")
def admin_course(request: Request, course_id: int):
    ctx = _ctx(request)
    c = ctx.db.one("SELECT * FROM courses WHERE id=? AND active=1", (course_id,))
    if c is None:
        raise HTTPException(404, "课程不存在")
    i18n = {}
    for tr in ctx.db.q("SELECT * FROM course_i18n WHERE course_id=?", (course_id,)):
        d = dict(tr)
        d["asset_url"] = ctx.storage.url(d["asset_key"]) if d["asset_key"] else None
        i18n[tr["lang"]] = d
    return {**{k: c[k] for k in c.keys()}, "required": bool(c["required"]), "downloadable": bool(c["downloadable"]),
            "published": bool(c["published"]), "is_new": bool(c["is_new"]),
            "cover_url": ctx.storage.url(c["cover_key"]) if c["cover_key"] else None,
            "tag_ids": [x["tag_id"] for x in ctx.db.q("SELECT tag_id FROM course_tags WHERE course_id=?", (course_id,))],
            "i18n": i18n}


@r.post("/courses")
def create_course(request: Request, body: CourseIn):
    return {"id": _save(_ctx(request), body, None)}


@r.put("/courses/{course_id}")
def update_course(request: Request, course_id: int, body: CourseIn):
    ctx = _ctx(request)
    if not ctx.db.one("SELECT 1 FROM courses WHERE id=? AND active=1", (course_id,)):
        raise HTTPException(404, "课程不存在")
    _save(ctx, body, course_id)
    return {"id": course_id}


@r.post("/courses/{course_id}/publish")
def publish(request: Request, course_id: int, published: bool = Body(..., embed=True)):
    """上架 / 下架。上架前要求中文内容完整、视频不在转码失败状态。"""
    ctx, t = _ctx(request), now()
    c = ctx.db.one("SELECT * FROM courses WHERE id=? AND active=1", (course_id,))
    if c is None:
        raise HTTPException(404, "课程不存在")
    if published:
        zh = ctx.db.one("SELECT * FROM course_i18n WHERE course_id=? AND lang='zh'", (course_id,))
        if zh is None or (c["kind"] != "link" and not zh["asset_key"]) or (c["kind"] == "link" and not zh["external_url"]):
            raise HTTPException(400, "中文内容不完整，不能上架")
        if zh["processing"] == "failed":
            raise HTTPException(400, "视频转码失败，请重新上传后再上架")
    ctx.db.x("UPDATE courses SET published=?, updated_at=?, published_at=COALESCE(published_at, CASE WHEN ? THEN ? END) WHERE id=?",
             (int(published), t, int(published), t[:10], course_id))
    return {"ok": True, "published": published}


@r.delete("/courses/{course_id}")
def delete_course(request: Request, course_id: int):
    """删除 = 软删除：前后台都不再显示，学习记录保留在库里（考核追溯用）。"""
    ctx = _ctx(request)
    ctx.db.x("UPDATE courses SET active=0, published=0, updated_at=? WHERE id=?", (now(), course_id))
    return {"ok": True}


# ======================= 上传 =======================
class UploadInit(BaseModel):
    kind: str            # cover | pdf | video
    filename: str
    size: int = 0


class UploadDone(BaseModel):
    kind: str
    key: str
    pages: int | None = None        # 前端用 pdf.js 读到的页数（S3 模式下后端拿不到文件时用）
    duration_s: int | None = None   # 前端从 <video> 读到的时长


@r.post("/uploads/init")
def upload_init(request: Request, body: UploadInit):
    try:
        return _ctx(request).media.init_upload(body.kind, body.filename, body.size)
    except MediaError as e:
        raise HTTPException(400, str(e))


@r.put("/uploads/local/{key:path}")
async def upload_local(request: Request, key: str):
    """本地模式的直传接口（S3 模式下浏览器直接 PUT 到预签名地址，不走这里）。边收边写盘，不整块读进内存。"""
    ctx = _ctx(request)
    if not hasattr(ctx.storage, "path") or not key.startswith("uploads/"):
        raise HTTPException(400, "非法上传")
    import os
    path = ctx.storage.path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
    return {"ok": True}


@r.post("/uploads/complete")
def upload_complete(request: Request, body: UploadDone):
    try:
        return _ctx(request).media.complete(body.kind, body.key, body.pages, body.duration_s)
    except MediaError as e:
        raise HTTPException(400, str(e))


@r.get("/uploads/job")
def upload_job(request: Request, key: str):
    return _ctx(request).media.job(key) or {"status": "none"}
