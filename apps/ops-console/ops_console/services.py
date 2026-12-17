"""业务服务层：界面、飞书机器人、定时脚本都调这里，不直接调适配器。
校验规则、审计、批量处理都集中在这一层——这就是壳真正的价值所在。"""
from typing import Dict, List, Optional

from . import audit
from .adapters.base import DmsAdapter
from .models import EditIn

ACTIONS = {"confirm", "push", "revoke", "merge", "split", "route_plan"}

# 示例规则：已推送的任务不允许改派送方。【示例，需按 DMS 实际规则校正】
LOCKED_STATUS_FOR_EDIT = {"已推送"}


class BusinessError(Exception):
    pass


class TaskService:
    def __init__(self, adapter: DmsAdapter):
        self.adapter = adapter

    def list_tasks(self, **filters):
        return self.adapter.list_tasks(**filters)

    def options(self, station: Optional[str] = None):
        return {"dispatchers": self.adapter.list_dispatchers(station),
                "couriers": self.adapter.list_couriers(station)}

    def edit(self, code: str, body: EditIn, operator: str, source: str):
        task = self.adapter.get_task(code)
        if not task:
            raise BusinessError("任务不存在")
        if task.status in LOCKED_STATUS_FOR_EDIT:
            raise BusinessError(f"任务状态为「{task.status}」，不能修改")
        if body.new_dispatcher not in self.adapter.list_dispatchers(task.station):
            raise BusinessError(f"派送方 {body.new_dispatcher} 不在该站点可选范围内")
        before = {"dispatcher": task.dispatcher, "pre_courier": task.pre_courier}
        updated = self.adapter.update_task(code, body.new_dispatcher, body.pre_courier)
        after = {"dispatcher": updated.dispatcher, "pre_courier": updated.pre_courier}
        audit.write(operator, source, "edit", [code], {"before": before, "after": after}, {"ok": True})
        return updated

    def action(self, action: str, ids: List[str], operator: str, source: str) -> Dict[str, str]:
        if action not in ACTIONS:
            raise BusinessError(f"未知操作：{action}")
        if not ids:
            raise BusinessError("请先选择任务")
        result = self.adapter.run_action(action, ids)
        audit.write(operator, source, action, ids, {}, result)
        return result


class ProblemService:
    """问题件工作台：查询、关单。"""

    def __init__(self, adapter: DmsAdapter):
        self.adapter = adapter

    def list_problems(self, waybill_nos=None, status_name=None):
        return self.adapter.list_problems(waybill_nos, status_name)

    def reasons(self):
        return self.adapter.list_close_reasons()

    def close(self, body, operator: str, source: str) -> Dict[str, str]:
        if not body.ids:
            raise BusinessError("请先选择问题件")
        if len(body.ids) > 200:
            raise BusinessError("一次最多关 200 单")
        remark = (body.remark or "").strip()
        if not remark:                                   # DMS 关单弹窗中备注为必填
            raise BusinessError("请填写关单备注")
        if len(remark) > 300:
            raise BusinessError("备注最多 300 字")
        reasons = {r["key"]: r for r in self.adapter.list_close_reasons()}
        r = reasons.get(body.reason)
        if not r:
            raise BusinessError("请选择有效的关单原因")
        kids = {c["key"]: c for c in r.get("children", [])}
        if kids and body.sub_reason not in kids:
            raise BusinessError("请选择二级分类")
        if not kids and body.sub_reason:
            raise BusinessError("该原因没有二级分类")
        sub = kids.get(body.sub_reason)
        code, sub_code = r.get("code"), (sub.get("code") if sub else None)
        if not code or (sub and not sub_code):
            name = f"{r['label']} / {sub['label']}" if sub else r["label"]
            raise BusinessError(f"关单原因「{name}」的 DMS 编码尚未配置，请补充 data/close_reasons.json")
        result = self.adapter.close_problems(body.ids, code, sub_code, remark)
        audit.write(operator, source, "close_problem", [str(i) for i in body.ids],
                    {"reason": body.reason, "sub_reason": body.sub_reason, "remark": remark}, result)
        return result
