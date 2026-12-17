"""操作日志：控制台所有写操作的审计记录。"""
from fastapi import APIRouter

from ...core import audit
from ...core.registry import Feature


def build(mode: str, gateway=None) -> APIRouter:
    r = APIRouter(prefix="/api", tags=["操作日志"])

    @r.get("/audit")
    def get_audit(limit: int = 100):
        return audit.recent(limit)

    return r


FEATURE = Feature(id="audit", title="操作日志", nav=[("console", "运营台"), ("audit", "操作日志")],
                  build=build, names_verified=True, route_known=False)
