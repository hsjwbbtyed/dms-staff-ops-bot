from fastapi import APIRouter

from ...core.errors import guard
from ...core.parse import parse_waybills
from .backend import DmsTrack, MockTrack
from .service import TrackService


def build(mode: str, gateway=None) -> APIRouter:
    svc = TrackService(DmsTrack(gateway) if mode == "dms" else MockTrack())
    r = APIRouter(prefix="/api/track", tags=["运单轨迹"])

    @r.get("")
    def track(waybills: str = ""):
        return guard(svc.query, parse_waybills(waybills))

    return r
