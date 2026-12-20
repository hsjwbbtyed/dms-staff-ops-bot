"""数据来源：演示数据（Mock）或真实 DMS（Dms）。

真实接口（来自 HAR「关单操作_log.har」，未用真实账号联调）：
  查询  POST /epss/web/work/all/page?pageNum=&pageSize=
  关单  POST /epss/web/abnormal/complete  {ids, handleResultDetail, handleResultDetailSub, remark}
关单原因字典：data/close_reasons.json（选项来自 DMS 弹窗截图，DMS 编码 code 待补）。可用 CLOSE_REASONS_FILE 指定。
"""
import copy
import datetime
import json
import os
from pathlib import Path
from typing import Dict, List

from concurrent.futures import ThreadPoolExecutor

from dms_core import DmsAuthError, DmsError, DmsRateLimited

from ...core.dms import DmsGateway
from ...core.parse import chunks
from .models import ProblemItem

QUERY_CHUNK = 50          # 一次最多给 DMS 多少个运单号
APP_ROOT = Path(__file__).resolve().parents[3]          # apps/dms-customization

# DMS 关单弹窗里的选项（截图）。演示模式的编码是假的；真实编码在 data/close_reasons.json 里补。
REASONS = [
    ("err-register", "错误登记", [("insufficient-evidence", "证据不足/无证据"), ("wrong-type", "问题件类型错误"),
                               ("wrong-report", "异常件上报错误")]),
    ("route-plan", "路线规划错误", [("parse-error", "解析错误"), ("pin-error", "打点错误")]),
    ("not-fake-sign", "非虚假签收", [("pod-ok", "POD合规"), ("redeliver-ok", "重派有效"), ("customer-confirmed", "客户确认收件")]),
    ("unresolvable", "问题无法解决", []),
    ("other", "其他", []),
]
DEFAULT_CLOSE = {"reason": "err-register", "sub_reason": "wrong-report", "remark": "1"}     # 一键关单：错误登记 / 异常件上报错误 / 备注 1
DEMO_REASONS = [{"key": k, "label": l, "code": f"demo-{k}",
                 "children": [{"key": ck, "label": cl, "code": f"demo-{ck}"} for ck, cl in ch]} for k, l, ch in REASONS]


def _seed_problems() -> List[ProblemItem]:
    rows = [("破损件", "包装严重破损", "处理中"), ("破损件", "内物破损/少件", "处理中"), ("疑似丢失", None, "处理中"),
            ("拦截件", "地址异常", "处理中"), ("多面单件", None, "处理中"), ("重单件", None, "已完结"),
            ("错分件", None, "处理中"), ("已取消订单件", None, "处理中")]
    return [ProblemItem(id=90000 + i, waybill_no=f"GFUS0100000000{i:04d}", type_name=t, sub_type_name=s,
                        status_name=st, command_name="请给指令" if st == "处理中" else None,
                        create_date=f"12/10/2026 09:{10 + i}:00") for i, (t, s, st) in enumerate(rows)]



class MockProblems:
    def __init__(self):
        self._problems: Dict[int, ProblemItem] = {p.id: p for p in _seed_problems()}

    def list_problems(self, waybill_nos=None, status_name=None, days=30):
        res = []
        for p in self._problems.values():
            if waybill_nos and p.waybill_no not in waybill_nos: continue
            if status_name and p.status_name != status_name: continue
            res.append(copy.deepcopy(p))
        return sorted(res, key=lambda p: p.id, reverse=True)

    def statuses(self, ids):
        """当前状态：{id: 状态名}；查不到的单不在结果里。"""
        return {i: self._problems[i].status_name for i in ids if i in self._problems}

    def list_close_reasons(self):
        return copy.deepcopy(DEMO_REASONS)

    def close_defaults(self):
        return dict(DEFAULT_CLOSE)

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


class DmsProblems:
    def __init__(self, gw: DmsGateway, reasons_file: str | None = None):
        self.gw = gw
        self.reasons_file = Path(reasons_file or os.environ.get("CLOSE_REASONS_FILE", APP_ROOT / "data" / "close_reasons.json"))

    def list_problems(self, waybill_nos=None, status_name=None, days=30):
        """运单号分批（每批 50 个）查询再合并，避免一次塞太多被 DMS 截断；时间范围默认近 30 天，可调大。"""
        end = datetime.date.today()
        begin = end - datetime.timedelta(days=days)
        groups = list(chunks(waybill_nos, QUERY_CHUNK)) if waybill_nos else [[]]
        out: List[ProblemItem] = []
        seen = set()
        for group in groups:
            body = {
                "orderNumberType": 1, "orderNumberList": group, "numberCodeList": [],
                "createGroupIdList": [], "dutyGroupList": [], "dutyGroupCategory": 0, "handleResultList": [],
                "arbitrationHandlerIdList": [], "assigneeGroupList": [], "handleCommandList": [],
                "beginTime": f"{begin} 00:00:00", "endTime": f"{end} 23:59:59", "timeType": 1, "sort": 4,
            }
            for page in range(1, 11):                       # 每批最多 10 页 × 50 条
                data = self.gw.data("POST", f"/epss/web/work/all/page?pageNum={page}&pageSize=50", body)
                for it in data.get("list") or []:
                    if it["id"] in seen:
                        continue
                    seen.add(it["id"])
                    i18n = it.get("i18nFields") or {}
                    p = ProblemItem(
                        id=it["id"], waybill_no=it.get("waybillNo", ""),
                        type_name=i18n.get("numberCodeI18nName") or str(it.get("numberCode")),
                        sub_type_name=i18n.get("subNumberCodeI18nName"),
                        status_name=i18n.get("statusI18nName") or str(it.get("status")),
                        command_name=i18n.get("handleCommandI18nName"), create_date=it.get("createDate"))
                    if not status_name or p.status_name == status_name:
                        out.append(p)
                if page >= int(data.get("pages") or 0):
                    break
        return out

    def list_close_reasons(self):
        if not self.reasons_file.exists():
            raise NotImplementedError(f"关单原因字典不存在：{self.reasons_file}")
        return json.loads(self.reasons_file.read_text(encoding="utf-8"))["reasons"]

    def close_defaults(self):
        if not self.reasons_file.exists():
            return None
        return json.loads(self.reasons_file.read_text(encoding="utf-8")).get("defaults")

    def statuses(self, ids):
        """每个问题件当前的状态（POST /epss/web/abnormal/v2/info {abnormalId}，已完结的返回 status=10）。
        单个查询失败（比如问题件不存在）就不放进结果里，由调用方当作「状态不明」继续处理；登录失效、限流照常抛出。"""
        def one(i):
            try:
                d = self.gw.data("POST", "/epss/web/abnormal/v2/info", {"abnormalId": i})
            except (DmsAuthError, DmsRateLimited):
                raise
            except DmsError:
                return i, None
            name = (d.get("i18nFields") or {}).get("statusI18nName")
            return i, ("已完结" if str(d.get("status")) == "10" else (name or str(d.get("status"))))
        with ThreadPoolExecutor(max_workers=5) as ex:
            return {i: s for i, s in ex.map(one, ids) if s is not None}

    def close_problems(self, ids, reason, sub_reason, remark) -> Dict[str, str]:
        body = {"ids": ids, "handleResultDetail": reason, "remark": remark}
        if sub_reason:
            body["handleResultDetailSub"] = sub_reason
        try:
            self.gw.call("POST", "/epss/web/abnormal/complete", body)
        except DmsAuthError:
            raise
        except DmsError as e:                           # 含限流 1100020：DMS 没执行，整批失败
            return {str(i): f"失败：{e.msg or e}" for i in ids}
        return {str(i): "已提交" for i in ids}          # DMS 只回「操作成功」，不保证已经关掉：页面会重新查询核对（两份抓包里关单后立刻查询都还是处理中）
