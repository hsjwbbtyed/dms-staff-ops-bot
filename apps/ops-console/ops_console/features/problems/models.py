from typing import List, Optional

from pydantic import BaseModel


class ProblemItem(BaseModel):
    """问题件（/epss/web/work/all/page 的列表项）"""
    id: int
    waybill_no: str
    type_name: str
    sub_type_name: Optional[str] = None
    status_name: str
    command_name: Optional[str] = None
    create_date: Optional[str] = None


class CloseIn(BaseModel):
    ids: List[int]
    reason: str                      # 详情（一级）key
    sub_reason: Optional[str] = None  # 二级分类 key
    remark: str
