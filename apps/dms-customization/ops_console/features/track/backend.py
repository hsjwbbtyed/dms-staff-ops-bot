"""数据来源：演示数据（Mock）或真实 DMS（Dms）。

真实接口（来自 HAR「运单轨迹_查询_log.har」，未用真实账号在本控制台联调）：
  轨迹  POST /waybill/track/list/private  {orderNos:[运单号…], queryType:"1", delStatus:"0"}
        → data:[{waybill:{waybillNo,…}, list:[{operationTime, location, operation_move, es_context,
                 pub_es_context, create_by_name,…}]}]    （list 新的在前）
  概要  POST /omswaybill-admin/web/waybill/delivery/maskList  {waybillNo, …其余过滤条件留空, pageNum:1, pageSize:10}
        → data.list[0]:{delivery(派送方), deptName, partitionName, courierWorkArea, targetCenterName, expressStatus,…}
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Tuple

from ...core.dms import DmsGateway
from .models import TrackEvent

_LIST_FILTERS = {k: "" for k in ("referenceNo", "airwaybillNo", "thirdWaybillNo", "referenceId", "deptId", "toState", "toCity",
                                 "expressType", "recordTime", "toName", "toPhone", "opTime", "complaintStatus", "returnLabel",
                                 "transferRequired", "packageNo", "beginTime", "endTime", "deliveryType")}
_LIST_ARRAYS = {k: [] for k in ("expressStatusList", "productCodeList", "centerFilterCenterIds", "returnTargetCenterIdList", "toCodeList")}


def _event(it: dict) -> TrackEvent:
    return TrackEvent(time=it.get("operationTime") or "", location=it.get("location"), code=str(it.get("operation_move") or it.get("corto") or "") or None,
                      internal=it.get("es_context"), public=it.get("pub_es_context"), operator=it.get("create_by_name"))


def _summary(row: dict) -> Dict[str, str]:
    pick = [("delivery", "派送方"), ("deptName", "站点"), ("partitionName", "分区"), ("courierWorkArea", "快递员区域"),
            ("targetCenterName", "目标中心"), ("createTime", "创建时间"), ("statusUpdateTime", "状态更新时间")]
    return {label: str(row[k]) for k, label in pick if row.get(k) not in (None, "")}      # 不取收/寄件人姓名、电话、地址


class DmsTrack:
    def __init__(self, gw: DmsGateway):
        self.gw = gw

    def tracks(self, waybill_nos: List[str]) -> Dict[str, List[TrackEvent]]:
        res = self.gw.call("POST", "/waybill/track/list/private", {"orderNos": waybill_nos, "queryType": "1", "delStatus": "0"})
        out: Dict[str, List[TrackEvent]] = {}
        for block in res.get("data") or []:
            no = ((block.get("waybill") or {}).get("waybillNo")) or ((block.get("list") or [{}])[0].get("order_no"))
            if no:
                out[no] = [_event(e) for e in block.get("list") or []]
        return out

    def summaries(self, waybill_nos: List[str]) -> Dict[str, Tuple[Dict[str, str], str]]:
        def one(no: str):
            try:
                data = self.gw.data("POST", "/omswaybill-admin/web/waybill/delivery/maskList",
                                    {"waybillNo": no, **_LIST_FILTERS, **_LIST_ARRAYS, "pageNum": 1, "pageSize": 10})
                rows = data.get("list") or []
                return no, ((_summary(rows[0]), "") if rows else ({}, "概要里没有这个运单"))
            except Exception as e:  # noqa: BLE001 - 概要取不到不影响轨迹
                return no, ({}, f"概要取不到：{type(e).__name__}")
        with ThreadPoolExecutor(max_workers=5) as ex:
            return dict(ex.map(one, waybill_nos))


class MockTrack:
    DEMO = {
        "GFUS01000000020001": [
            ("14:02:10 星期三, 16/12/2026", "DEMO01", "208", "The courier DEMO-DRIVER is out for delivery", "Out for Delivery", "demo-driver"),
            ("08:30:00 星期三, 16/12/2026", "DEMO01", "201", "Signed in at station DEMO01", "Arrived at GOFO Delivery Station", "demo-clerk"),
            ("22:15:00 星期二, 15/12/2026", "DEMO.H", "411", "Vehicle 1001 left from DEMO.H", "Departed GOFO Regional Hub", "demo-hub"),
        ],
        "GFUS01000000020002": [
            ("16:40:00 星期二, 15/12/2026", "DEMO01", "206", "**Delivery failed, type : No Access", "Delivery Exception", "demo-driver"),
        ],
    }

    def tracks(self, waybill_nos: List[str]) -> Dict[str, List[TrackEvent]]:
        return {n: [TrackEvent(time=t, location=l, code=c, internal=i, public=p, operator=o) for t, l, c, i, p, o in self.DEMO[n]]
                for n in waybill_nos if n in self.DEMO}

    def summaries(self, waybill_nos: List[str]) -> Dict[str, Tuple[Dict[str, str], str]]:
        return {n: ({"派送方": "DEMO-DSP", "站点": "DEMO01"}, "") for n in waybill_nos if n in self.DEMO}
