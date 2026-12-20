from typing import Dict, List, Optional

from ...core import audit
from ...core.errors import BusinessError
from .models import EditIn

ACTIONS = {"confirm", "push", "revoke", "merge", "split", "route_plan"}

# 示例规则：已推送的任务不允许改派送方。【示例，需按 DMS 实际规则校正】
LOCKED_STATUS_FOR_EDIT = {"已推送"}


class TaskService:
    def __init__(self, backend):
        self.backend = backend

    def list_tasks(self, **filters):
        return self.backend.list_tasks(**filters)

    def options(self, station: Optional[str] = None):
        return {"dispatchers": self.backend.list_dispatchers(station),
                "couriers": self.backend.list_couriers(station)}

    def edit(self, code: str, body: EditIn, operator: str, source: str):
        task = self.backend.get_task(code)
        if not task:
            raise BusinessError("任务不存在")
        if task.status in LOCKED_STATUS_FOR_EDIT:
            raise BusinessError(f"任务状态为「{task.status}」，不能修改")
        if body.new_dispatcher not in self.backend.list_dispatchers(task.station):
            raise BusinessError(f"派送方 {body.new_dispatcher} 不在该站点可选范围内")
        before = {"dispatcher": task.dispatcher, "pre_courier": task.pre_courier}
        updated = self.backend.update_task(code, body.new_dispatcher, body.pre_courier)
        after = {"dispatcher": updated.dispatcher, "pre_courier": updated.pre_courier}
        audit.write(operator, source, "edit", [code], {"before": before, "after": after}, {"ok": True})
        return updated

    def action(self, action: str, ids: List[str], operator: str, source: str) -> Dict[str, str]:
        if action not in ACTIONS:
            raise BusinessError(f"未知操作：{action}")
        if not ids:
            raise BusinessError("请先选择任务")
        result = self.backend.run_action(action, ids)
        audit.write(operator, source, action, ids, {}, result)
        return result
