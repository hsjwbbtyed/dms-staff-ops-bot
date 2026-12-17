from typing import List, Optional

from pydantic import BaseModel


class Task(BaseModel):
    """派送任务（字段对应 DMS「派送任务列表」页面）"""
    code: str
    station: str
    dispatcher: str
    area_name: str
    route_name: str
    gen_mode: str
    split_mode: str
    dispatch_mode: str
    dispatch_date: str
    waybill_count: int
    status: str                   # 待确认 / 已确认 / 已推送 / 已撤回（演示用状态）
    pre_courier: Optional[str] = None
    zipcodes: List[str] = []


class EditIn(BaseModel):
    new_dispatcher: str
    pre_courier: Optional[str] = None


class ActionIn(BaseModel):
    ids: List[str]
