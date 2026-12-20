from fastapi import APIRouter, Header

from ...core.errors import guard
from ...core.parse import parse_waybills
from .backend import DmsProblems, MockProblems
from .models import CloseIn
from .service import ProblemService


def build(mode: str, gateway=None) -> APIRouter:
    svc = ProblemService(DmsProblems(gateway) if mode == "dms" else MockProblems())
    r = APIRouter(prefix="/api", tags=["问题件工作台"])

    @r.get("/problems")
    def list_problems(waybills: str = None, status: str = None, days: int = 30):
        return guard(svc.list_problems, parse_waybills(waybills) or None, status, days)

    @r.get("/close-defaults")
    def close_defaults():
        return guard(svc.defaults)

    @r.get("/close-reasons")
    def close_reasons():
        return guard(svc.reasons)

    @r.post("/problems/close")
    def close(body: CloseIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
        return guard(svc.close, body, x_operator, x_source)

    return r
