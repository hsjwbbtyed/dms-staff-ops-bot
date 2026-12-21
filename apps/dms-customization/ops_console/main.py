"""站点运营台入口：按 features/ 里登记的模块组装后端路由，并按 DMS 菜单层级提供导航。"""
import hmac
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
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
    key = os.environ.get("CONSOLE_ACCESS_KEY", "")

    if key:
        # 没有账号体系：拿到「带 key 的链接」的人都能用。第一次用链接打开会记一个 cookie，之后不用再带。没配 key = 不检查。
        @app.middleware("http")
        async def _link_key(request: Request, call_next):
            if request.url.path == "/api/health":
                return await call_next(request)
            given = request.query_params.get("key", "")
            if given and hmac.compare_digest(given, key):
                resp = RedirectResponse(request.url.path or "/")
                resp.set_cookie("console_key", key, httponly=True, samesite="lax", max_age=365 * 86400)
                return resp
            if hmac.compare_digest(request.cookies.get("console_key", ""), key):
                return await call_next(request)
            return JSONResponse({"detail": "需要带访问密钥的链接才能打开"}, status_code=401)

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
