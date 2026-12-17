from fastapi import APIRouter, Header

from ...core.errors import guard
from .backend import COMMANDS, DmsStock, MockStock
from .models import OrderIn
from .service import RedeliveryService


def build(mode: str, gateway=None) -> APIRouter:
    svc = RedeliveryService(DmsStock(gateway) if mode == "dms" else MockStock())
    r = APIRouter(prefix="/api/redelivery", tags=["退回站点管理"])

    @r.get("/commands")
    def commands():
        return [{"code": k, "name": v} for k, v in COMMANDS.items()]

    @r.get("/stock")
    def stock(waybills: str = ""):
        nos = [x.strip() for x in waybills.replace("\n", ",").replace(" ", ",").split(",") if x.strip()]
        return guard(svc.list_stock, nos)

    @r.post("/order")
    def order(body: OrderIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
        return guard(svc.give_order, body.ids, body.command, x_operator, x_source)

    return r
