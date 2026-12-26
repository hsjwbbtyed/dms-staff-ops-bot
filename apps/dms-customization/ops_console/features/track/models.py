from typing import Dict, List, Optional

from pydantic import BaseModel


class TrackEvent(BaseModel):
    time: str                              # DMS 给的原样文本，如 "20:31:26 星期四, 16/04/2026"（站点当地时间，新的在前）
    location: Optional[str] = None         # 站点 / 转运中心
    code: Optional[str] = None             # 操作码，如 206 派送失败、208 派送中、500 分拣扫描
    internal: Optional[str] = None         # 内部描述 es_context
    public: Optional[str] = None           # 对客户展示的文案 pub_es_context（没有的节点为空）
    operator: Optional[str] = None


class TrackResult(BaseModel):
    waybill_no: str
    found: bool
    events: List[TrackEvent] = []
    summary: Dict[str, str] = {}           # 派送方、站点、区域等概要（只放非个人信息）
    note: Optional[str] = None             # 没查到 / 概要取不到时的说明
