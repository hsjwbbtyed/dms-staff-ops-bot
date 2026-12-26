from __future__ import annotations

from typing import List

from ...core.errors import BusinessError
from .models import TrackResult

MAX_BATCH = 20


class TrackService:
    def __init__(self, backend):
        self.backend = backend

    def query(self, waybill_nos: List[str]) -> List[TrackResult]:
        if not waybill_nos:
            raise BusinessError("请输入运单号")
        if len(waybill_nos) > MAX_BATCH:
            raise BusinessError(f"一次最多查 {MAX_BATCH} 个运单号")
        tracks = self.backend.tracks(waybill_nos)
        summaries = self.backend.summaries([n for n in waybill_nos if tracks.get(n)])
        out = []
        for n in waybill_nos:
            ev = tracks.get(n) or []
            if not ev:
                out.append(TrackResult(waybill_no=n, found=False, note="没有查到轨迹（单号不对，或这个账号看不到）"))
                continue
            summary, note = summaries.get(n, ({}, ""))
            out.append(TrackResult(waybill_no=n, found=True, events=ev, summary=summary, note=note or None))
        return out
