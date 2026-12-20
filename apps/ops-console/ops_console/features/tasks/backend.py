"""数据来源：演示数据（Mock）或真实 DMS（Dms）。

真实 DMS：机器人的 DmsClient.driver_tasks() 已有只读接口
  POST /task-service/admin/b3/apple/hubAssignTask/pageList（按预分快递员查），列表页的完整查询条件和
编辑 / 合并 / 确认 / 推送 / 撤回的写接口还没抓包，所以 Dms 版暂不可用。
"""
import copy
from typing import Dict, List

from .models import Task

_TRANSITIONS = {            # action: (允许的当前状态, 目标状态)
    "confirm": ({"待确认", "已撤回"}, "已确认"),
    "push": ({"已确认"}, "已推送"),
    "revoke": ({"已推送"}, "已撤回"),
}


def _seed() -> List[Task]:
    rows = [
        ("CNO-PRG", "CNO-039", "CNO-039-C", "按运单分布", "待确认"),
        ("CNO-PRG", "CNO-039", "CNO-039-B", "按运单分布", "待确认"),
        ("CNO-PRG", "CNO-039", "CNO-039-A", "按运单分布", "已确认"),
        ("CNO-self", "CNO-014", "CNO-014-C", "按序号段", "待确认"),
        ("CNO-self", "CNO-014", "CNO-014-B", "按序号段", "待确认"),
        ("CNO-self", "CNO-014", "CNO-014-A", "按序号段", "已推送"),
        ("CNO-self", "CNO-021", "CNO-021-A", "按序号段", "待确认"),
        ("CNO-PRG", "CNO-027", "CNO-027-A", "按运单分布", "已确认"),
        ("CNO-self", "CNO-033", "CNO-033-A", "按序号段", "已撤回"),
        ("CNO-PRG", "CNO-045", "CNO-045-A", "按运单分布", "待确认"),
    ]
    out = []
    for i, (disp, area, route, split, status) in enumerate(rows):
        out.append(Task(
            code=f"TASK20261213174{34 - i:02d}", station="CNO01", dispatcher=disp,
            area_name=area, route_name=route, gen_mode="任务拆解", split_mode=split,
            dispatch_mode="路区模式", dispatch_date="12/13/2026",
            waybill_count=30 + (i * 17) % 90, status=status,
            zipcodes=["92586", "92571-2810", "92586-3493"],
        ))
    return out



class MockTasks:
    def __init__(self):
        self._tasks: Dict[str, Task] = {t.code: t for t in _seed()}

    def list_tasks(self, station=None, status=None, dispatcher=None, keyword=None):
        res = []
        for t in self._tasks.values():
            if station and t.station != station: continue
            if status and t.status != status: continue
            if dispatcher and t.dispatcher != dispatcher: continue
            if keyword and keyword.lower() not in (t.code + t.route_name + t.area_name).lower(): continue
            res.append(copy.deepcopy(t))
        return sorted(res, key=lambda t: t.code, reverse=True)

    def get_task(self, code):
        t = self._tasks.get(code)
        return copy.deepcopy(t) if t else None

    def list_dispatchers(self, station=None):
        return ["CNO-self", "CNO-PRG", "CNO-ABC"]

    def list_couriers(self, station=None):
        return ["Courier-A", "Courier-B", "Courier-C"]

    def update_task(self, code, new_dispatcher, pre_courier):
        t = self._tasks[code]
        t.dispatcher = new_dispatcher
        t.pre_courier = pre_courier
        return copy.deepcopy(t)

    def run_action(self, action, codes):
        result: Dict[str, str] = {}
        if action in _TRANSITIONS:
            allowed, target = _TRANSITIONS[action]
            for c in codes:
                t = self._tasks.get(c)
                if not t:
                    result[c] = "失败：任务不存在"
                elif t.status not in allowed:
                    result[c] = f"失败：当前状态「{t.status}」不能执行该操作"
                else:
                    t.status = target
                    result[c] = f"成功 → {target}"
        elif action == "merge":
            ts = [self._tasks[c] for c in codes if c in self._tasks]
            if len(ts) < 2 or len({(t.station, t.dispatcher) for t in ts}) != 1:
                return {c: "失败：合并需选 ≥2 个同站点、同派送方的任务" for c in codes}
            main = ts[0]
            for t in ts[1:]:
                main.waybill_count += t.waybill_count
                main.zipcodes = sorted(set(main.zipcodes) | set(t.zipcodes))
                del self._tasks[t.code]
                result[t.code] = f"已并入 {main.code}"
            result[main.code] = "合并后保留"
        else:   # split / route_plan 等：框架占位
            for c in codes:
                result[c] = f"未实现：{action}（待接入）"
        return result



class DmsTasks:
    def __init__(self, gw):
        self.gw = gw

    def _todo(self, what):
        raise NotImplementedError(f"派送任务列表尚未接入真实 DMS：{what}（需抓包）")

    def list_tasks(self, **_): self._todo("查询")
    def get_task(self, code): self._todo("查询单个任务")
    def list_dispatchers(self, station=None): self._todo("派送方列表")
    def list_couriers(self, station=None): self._todo("快递员列表")
    def update_task(self, code, new_dispatcher, pre_courier): self._todo("编辑")
    def run_action(self, action, codes): self._todo(action)
