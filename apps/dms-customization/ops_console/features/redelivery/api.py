from fastapi import APIRouter, Header

from ...core.errors import guard
from ...core.parse import parse_waybills
from .backend import COMMANDS, DmsStock, MockStock
from .models import CancelIn, OrderIn
from .service import RedeliveryService


def build(mode: str, gateway=None) -> APIRouter:
    svc = RedeliveryService(DmsStock(gateway) if mode == "dms" else MockStock())
    r = APIRouter(prefix="/api/redelivery", tags=["退回站点管理"])

    @r.get("/commands")
    def commands():
        return [{"code": k, "name": v} for k, v in COMMANDS.items()]

    @r.get("/stock")
    def stock(waybills: str = "", days: int = 30):
        return guard(svc.list_stock, parse_waybills(waybills), days)

    @r.post("/order")
    def order(body: OrderIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
        return guard(svc.give_order, body.ids, body.command, x_operator, x_source)


    @r.post("/cancel")
    def cancel(body: CancelIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
        return guard(svc.cancel_order, body.ids, x_operator, x_source)

    return r
