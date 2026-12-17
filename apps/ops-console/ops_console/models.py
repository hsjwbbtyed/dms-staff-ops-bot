from typing import List, Optional

from pydantic import BaseModel


class Task(BaseModel):
    """派送任务（字段对应 DMS「派送任务列表」页面）"""
    code: str                     # 任务编码，如 TASK2026121317434
    station: str                  # 站点，如 CNO01
    dispatcher: str               # 派送方，如 CNO-self
    area_name: str                # 快递员区域名称
    route_name: str               # 快递员路线
    gen_mode: str                 # 生成方式（任务拆解…）
    split_mode: str               # 拆分模式（按运单分布 / 按序号段）
    dispatch_mode: str            # 派送模式（路区模式…）
    dispatch_date: str            # 派送日期
    waybill_count: int            # 运单数量
    status: str                   # 待确认 / 已确认 / 已推送 / 已撤回
    pre_courier: Optional[str] = None   # 预分快递员
    zipcodes: List[str] = []


class EditIn(BaseModel):
    new_dispatcher: str
    pre_courier: Optional[str] = None


class ActionIn(BaseModel):
    ids: List[str]


class ProblemItem(BaseModel):
    """问题件（DMS「问题件工作台」一条记录，对应 /epss/web/work/all/page 的列表项）"""
    id: int                          # 问题件 ID（关单时传这个）
    waybill_no: str                  # 运单号
    type_name: str                   # 问题类型，如 破损件
    sub_type_name: Optional[str] = None   # 子类型，如 包装严重破损
    status_name: str                 # 处理中 / 已完结 …
    command_name: Optional[str] = None    # 处理指令
    create_date: Optional[str] = None


class CloseIn(BaseModel):
    ids: List[int]
    reason: str                      # 关单原因 key（一级）
    sub_reason: Optional[str] = None  # 二级分类 key
    remark: str                      # 备注 / 关单说明
