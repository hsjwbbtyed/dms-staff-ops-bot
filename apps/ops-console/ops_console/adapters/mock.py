"""内存模拟适配器：没有 DMS 凭证时用它跑通整套界面和流程。数据按截图里的字段造。"""
import copy
from typing import Dict, List, Optional

from ..models import ProblemItem, Task
from .base import DmsAdapter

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


_DEMO_REASONS = [
 {
  "key": "err-register",
  "label": "错误登记",
  "code": "demo-err-register",
  "children": [
   {
    "key": "insufficient-evidence",
    "label": "证据不足/无证据",
    "code": "demo-insufficient-evidence"
   },
   {
    "key": "wrong-type",
    "label": "问题件类型错误",
    "code": "demo-wrong-type"
   },
   {
    "key": "wrong-report",
    "label": "异常件上报错误",
    "code": "demo-wrong-report"
   }
  ]
 },
 {
  "key": "route-plan",
  "label": "路线规划错误",
  "code": "demo-route-plan",
  "children": [
   {
    "key": "parse-error",
    "label": "解析错误",
    "code": "demo-parse-error"
   },
   {
    "key": "pin-error",
    "label": "打点错误",
    "code": "demo-pin-error"
   }
  ]
 },
 {
  "key": "not-fake-sign",
  "label": "非虚假签收",
  "code": "demo-not-fake-sign",
  "children": [
   {
    "key": "pod-ok",
    "label": "POD合规",
    "code": "demo-pod-ok"
   },
   {
    "key": "redeliver-ok",
    "label": "重派有效",
    "code": "demo-redeliver-ok"
   },
   {
    "key": "customer-confirmed",
    "label": "客户确认收件",
    "code": "demo-customer-confirmed"
   }
  ]
 },
 {
  "key": "unresolvable",
  "label": "问题无法解决",
  "code": "demo-unresolvable",
  "children": []
 },
 {
  "key": "other",
  "label": "其他",
  "code": "demo-other",
  "children": []
 }
]   # 选项来自截图；code 为演示值


def _seed_problems() -> List[ProblemItem]:
    rows = [("破损件", "包装严重破损", "处理中"), ("破损件", "内物破损/少件", "处理中"), ("疑似丢失", None, "处理中"),
            ("拦截件", "地址异常", "处理中"), ("多面单件", None, "处理中"), ("重单件", None, "已完结"),
            ("错分件", None, "处理中"), ("已取消订单件", None, "处理中")]
    return [ProblemItem(id=90000 + i, waybill_no=f"GFUS0100000000{i:04d}", type_name=t, sub_type_name=s,
                        status_name=st, command_name="请给指令" if st == "处理中" else None,
                        create_date=f"12/10/2026 09:{10 + i}:00") for i, (t, s, st) in enumerate(rows)]


class MockAdapter(DmsAdapter):
    name = "mock"

    def __init__(self):
        self._tasks: Dict[str, Task] = {t.code: t for t in _seed()}
        self._problems: Dict[int, ProblemItem] = {p.id: p for p in _seed_problems()}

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

    # ---- 问题件工作台 ----
    def list_problems(self, waybill_nos=None, status_name=None):
        res = []
        for p in self._problems.values():
            if waybill_nos and p.waybill_no not in waybill_nos: continue
            if status_name and p.status_name != status_name: continue
            res.append(copy.deepcopy(p))
        return sorted(res, key=lambda p: p.id, reverse=True)

    def list_close_reasons(self):
        return copy.deepcopy(_DEMO_REASONS)

    def close_problems(self, ids, reason, sub_reason, remark):
        out: Dict[str, str] = {}
        for i in ids:
            p = self._problems.get(i)
            if not p:
                out[str(i)] = "失败：问题件不存在"
            elif p.status_name == "已完结":
                out[str(i)] = "失败：已是完结状态"
            else:
                p.status_name = "已完结"; p.command_name = None
                out[str(i)] = "成功"
        return out
