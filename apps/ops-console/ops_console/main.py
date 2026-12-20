"""站点运营台入口：按 features/ 里登记的模块组装后端路由，并按 DMS 菜单层级提供导航。"""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .core.dms import DmsGateway
from .core.registry import nav_tree
from .features import ALL

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


def create_app(mode: str | None = None, gateway: DmsGateway | None = None, features=None) -> FastAPI:
    mode = (mode or os.environ.get("ADAPTER", "mock")).lower()
    features = features or ALL
    if mode == "dms" and gateway is None:
        gateway = DmsGateway()
    app = FastAPI(title="Ops Console")
    for f in features:
        if f.build:
            app.include_router(f.build(mode, gateway))

    @app.get("/api/health")
    def health():
        return {"ok": True, "adapter": mode}

    @app.get("/api/meta")
    def meta():
        return {"adapter": mode}

    @app.get("/api/nav")
    def nav():
        return nav_tree(features)

    app.mount("/static", StaticFiles(directory=FRONTEND), name="static")

    @app.get("/")
    def index():
        return FileResponse(FRONTEND / "index.html")

    return app


app = create_app()
