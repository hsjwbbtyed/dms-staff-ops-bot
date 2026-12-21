"""校验 + 审计。重派前的业务提示取自《GUS 站点异常件 & 退件处理流程》。"""
from __future__ import annotations

from typing import Dict, List

from ...core import audit
from ...core.errors import BusinessError
from .backend import COMMANDS

MAX_BATCH = 200

# SOP：这些原因属于「不可重派」，重派前应先更正地址/换单或联系收件人。只提示，不拦截（DMS 允许下达）。
NOT_REDELIVERABLE = ("地址错误", "地址不详", "禁行", "禁止投递", "超派送范围", "超出派送范围",
                     "收件人拒收", "电话错误", "联系不上")


def sop_warning(problem_name: str | None) -> str | None:
    if problem_name and any(k in problem_name for k in NOT_REDELIVERABLE):
        return "按 SOP 属不可重派原因：确认地址已更正（换地址须先换面单）或已联系收件人后再重派"
    return None


class RedeliveryService:
    def __init__(self, backend):
        self.backend = backend

    def list_stock(self, waybill_nos: List[str], days: int = 30):
        if not waybill_nos:
            raise BusinessError("请输入运单号")
        if len(waybill_nos) > MAX_BATCH:
            raise BusinessError(f"一次最多查 {MAX_BATCH} 个运单号")
        rows = self.backend.list_stock(waybill_nos, max(1, min(int(days), 365)))
        return [dict(r.model_dump(), sop_warning=sop_warning(r.problem_name)) for r in rows]

    def give_order(self, ids: List[str], command: int, operator: str, source: str) -> Dict[str, str]:
        if command not in COMMANDS:
            raise BusinessError("该指令尚未接入（目前只支持「重派」）")
        ids = [str(i).strip() for i in ids if str(i).strip()]
        if not ids:
            raise BusinessError("请先勾选库内件")
        if len(ids) > MAX_BATCH:
            raise BusinessError(f"一次最多 {MAX_BATCH} 单")
        result = self.backend.give_order(ids, command, operator)
        audit.write(operator, source, "give_order", ids, {"command": command, "command_name": COMMANDS[command]}, result)
        return result

    def cancel_order(self, ids: List[str], operator: str, source: str) -> Dict[str, str]:
        ids = [str(i).strip() for i in ids if str(i).strip()]
        if not ids:
            raise BusinessError("请先勾选已下达指令的库内件")
        if len(ids) > MAX_BATCH:
            raise BusinessError(f"一次最多 {MAX_BATCH} 单")
        result = self.backend.cancel_order(ids, operator)
        audit.write(operator, source, "cancel_order", ids, {}, result)
        return result
