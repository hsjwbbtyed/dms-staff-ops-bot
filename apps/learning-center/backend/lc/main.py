"""学习中心后端入口。uvicorn lc.main:app --port 8001"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import admin, user
from .config import Settings
from .db import DB
from .services.catalog import Catalog
from .services.media import MediaService
from .services.progress import ProgressService
from .storage import LocalStorage, Storage, make_storage


@dataclass
class Ctx:
    settings: Settings
    db: DB
    storage: Storage
    progress: ProgressService
    catalog: Catalog
    media: MediaService


def create_app(settings: Settings | None = None, storage: Storage | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    db = DB(s.db_path)
    st = storage or make_storage(s)
    prog = ProgressService(db, s)
    ctx = Ctx(s, db, st, prog, Catalog(db, st, prog), MediaService(db, st))
    if s.seed_demo:
        from .seed import seed_if_empty
        seed_if_empty(db)
        if isinstance(st, LocalStorage):
            from .stars import add_local_preview
            add_local_preview(db, s.media_dir)

    app = FastAPI(title="学习中心 API", version="0.1.0")
    app.state.ctx = ctx
    if s.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_methods=["*"], allow_headers=["*"])
    app.include_router(user.r)
    app.include_router(admin.r)

    @app.get("/api/health")
    def health():
        return {"ok": True, "storage": s.storage}

    if isinstance(st, LocalStorage):
        Path(s.media_dir).mkdir(parents=True, exist_ok=True)
        app.mount("/media", StaticFiles(directory=s.media_dir), name="media")
    if s.frontend_dist and Path(s.frontend_dist).is_dir():
        dist = Path(s.frontend_dist)
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{full_path:path}")
        def spa(full_path: str):                 # 前端路由都回 index.html
            f = dist / full_path
            return FileResponse(f if full_path and f.is_file() else dist / "index.html")
    return app


app = create_app()
