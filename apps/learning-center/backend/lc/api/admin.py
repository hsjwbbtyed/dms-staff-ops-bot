"""后台管理接口（管理员页面另做；这里先给分类、标签的增删改，以及只在后台可见的下载记录 / 学习行为）。
TODO：管理员鉴权；课程上传（图文只收 PDF）。"""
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


def _ctx(request: Request):
    return request.app.state.ctx


def _crud(table: str):
    def create(request: Request, body: LabelIn):
        db = _ctx(request).db
        if not body.code.strip() or not body.names.get("zh"):
            raise HTTPException(400, "code 和中文名必填")
        if db.one(f"SELECT 1 FROM {table} WHERE code=?", (body.code,)):
            raise HTTPException(400, "code 已存在")
        return {"id": db.x(f"INSERT INTO {table}(code,name_json,sort,active) VALUES(?,?,?,?)",
                           (body.code.strip(), json.dumps(body.names, ensure_ascii=False), body.sort, int(body.active)))}

    def update(request: Request, item_id: int, body: LabelIn):
        db = _ctx(request).db
        if not db.one(f"SELECT 1 FROM {table} WHERE id=?", (item_id,)):
            raise HTTPException(404, "不存在")
        db.x(f"UPDATE {table} SET code=?, name_json=?, sort=?, active=? WHERE id=?",
             (body.code.strip(), json.dumps(body.names, ensure_ascii=False), body.sort, int(body.active), item_id))
        return {"ok": True}

    def delete(request: Request, item_id: int):
        db = _ctx(request).db
        if table == "categories" and db.one("SELECT 1 FROM courses WHERE category_id=? AND active=1", (item_id,)):
            raise HTTPException(400, "该分类下还有课程，请先移走课程或停用分类")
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
