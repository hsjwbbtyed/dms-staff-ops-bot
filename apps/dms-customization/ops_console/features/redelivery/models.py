from typing import List, Optional

from pydantic import BaseModel


class StockItem(BaseModel):
    """一条库内件（/ops/centerStore/findStockArticleWaybillList 的列表项）"""
    id: str                               # 下达指令时用这个（DMS 里是字符串）
    waybill_no: str
    status_name: str                      # 运单状态，如 上架
    station: Optional[str] = None         # 站点
    center: Optional[str] = None          # 转运中心
    storage_no: Optional[str] = None      # 库位
    problem_name: Optional[str] = None    # 问题类型，如 地址错误/不详
    command: Optional[int] = None         # 当前指令码，2 = 重派
    command_name: Optional[str] = None
    command_by: Optional[str] = None
    command_time: Optional[str] = None
    return_time: Optional[str] = None     # 退回时间
    contact: Optional[str] = None         # 是否联系收件人
    feedback: Optional[str] = None        # 收件人反馈
    customer: Optional[str] = None


class OrderIn(BaseModel):
    ids: List[str]
    command: int


class CancelIn(BaseModel):
    ids: List[str]
