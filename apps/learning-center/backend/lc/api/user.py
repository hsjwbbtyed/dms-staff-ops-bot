"""学员端接口（前端用户页面用）。身份：开发阶段取请求头 X-User；接入 DSP 系统后改为从登录态取。"""
from __future__ import annotations

import posixpath

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ..i18n import LANGS, norm
from ..services.progress import now
from ..storage import rewrite_playlist

r = APIRouter(prefix="/api/v1", tags=["学员端"])

EVENT_TYPES = {"open", "heartbeat", "video_progress", "pdf_page", "link_open", "mark_done", "restart"}


class EventIn(BaseModel):
    type: str
    delta_s: int | None = None          # 本次心跳计入的学习秒数（前端只在内容可见 / 视频播放时累计）
    buckets: list[int] | None = None    # 视频：本次新播放过的 10 秒段序号
    duration_s: int | None = None
    page: int | None = None             # PDF：当前看到第几页
    pages: int | None = None


def _ctx(request: Request):
    return request.app.state.ctx


def _user(request: Request, x_user: str | None) -> str:
    return (x_user or "").strip() or _ctx(request).settings.default_user


def _role(x_role: str | None) -> str:
    """学员身份：dsp（车队管理者）或 driver（司机）。开发期取 X-Role 头，接入登录后从账号角色取。"""
    return x_role if x_role in ("dsp", "driver") else "dsp"


@r.get("/meta")
def meta(request: Request, lang: str = "zh", x_user: str | None = Header(None), x_role: str | None = Header(None)):
    c, lang = _ctx(request), norm(lang)
    return {"languages": LANGS, "user": _user(request, x_user), "role": _role(x_role), "categories": c.catalog.categories(lang),
            "tags": c.catalog.tags(lang), "statuses": c.catalog.status_options(lang)}


@r.get("/courses")
def courses(request: Request, lang: str = "zh", category: str | None = None, tag: str | None = None,
            status: str | None = None, q: str | None = None, required_only: bool = False,
            x_user: str | None = Header(None), x_role: str | None = Header(None)):
    return _ctx(request).catalog.list(_user(request, x_user), norm(lang), category, tag, status, q, required_only, _role(x_role))


@r.get("/courses/{course_id}")
def course(request: Request, course_id: int, lang: str = "zh", x_user: str | None = Header(None),
           x_role: str | None = Header(None)):
    d = _ctx(request).catalog.detail(_user(request, x_user), course_id, norm(lang), _role(x_role))
    if d is None:
        raise HTTPException(404, "课程不存在")
    return d


@r.post("/courses/{course_id}/events")
def event(request: Request, course_id: int, ev: EventIn, lang: str = "zh", x_user: str | None = Header(None),
          x_role: str | None = Header(None)):
    c = _ctx(request)
    if ev.type not in EVENT_TYPES:
        raise HTTPException(400, "未知事件")
    row = c.catalog.course_row(course_id, _role(x_role))
    if row is None:
        raise HTTPException(404, "课程不存在")
    return c.progress.handle(_user(request, x_user), dict(row), c.catalog.media(course_id, norm(lang)), ev.model_dump())


@r.get("/progress/summary")
def summary(request: Request, lang: str = "zh", x_user: str | None = Header(None), x_role: str | None = Header(None)):
    return _ctx(request).catalog.summary(_user(request, x_user), norm(lang), _role(x_role))


@r.get("/records")
def records(request: Request, lang: str = "zh", x_user: str | None = Header(None), x_role: str | None = Header(None)):
    return _ctx(request).catalog.records(_user(request, x_user), norm(lang), _role(x_role))


@r.post("/courses/{course_id}/download")
def download(request: Request, course_id: int, lang: str = "zh", x_user: str | None = Header(None),
             x_role: str | None = Header(None)):
    """下载：返回文件地址，同时在后台留存下载记录（前端不展示，用于后续考核）。后台没勾「可下载」的不给下。"""
    c, lang = _ctx(request), norm(lang)
    row = c.catalog.course_row(course_id, _role(x_role))
    if row is None or not row["downloadable"]:
        raise HTTPException(403, "该内容不允许下载")
    m = c.catalog.media(course_id, lang)
    url = m.get("pdf_url") or m.get("mp4_url")
    if not url:
        raise HTTPException(400, "该内容不支持下载")
    c.db.x("INSERT INTO downloads(user_id,course_id,lang,ts) VALUES(?,?,?,?)", (_user(request, x_user), course_id, lang, now()))
    return {"url": url}


@r.get("/media/hls/{course_id}/{lang}/{path:path}")
def hls(request: Request, course_id: int, lang: str, path: str):
    """S3 模式：读出 m3u8，把分片改写成预签名地址（私有桶也能分片播放）。"""
    c = _ctx(request)
    tr = c.catalog._i18n(course_id, norm(lang))
    if tr is None or not (tr["asset_key"] or "").endswith(".m3u8"):
        raise HTTPException(404, "没有视频")
    base = posixpath.dirname(tr["asset_key"])
    key = posixpath.normpath(posixpath.join(base, path))
    if not key.startswith(base + "/") or not key.endswith(".m3u8"):
        raise HTTPException(400, "非法路径")
    text = rewrite_playlist(c.storage.read_text(key), key, c.storage.url,
                            lambda rel: f"/api/v1/media/hls/{course_id}/{tr['lang']}/{posixpath.join(posixpath.dirname(path), rel)}")
    return Response(text, media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
