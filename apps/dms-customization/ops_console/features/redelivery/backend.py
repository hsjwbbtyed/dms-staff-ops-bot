"""数据来源：演示数据（Mock）或真实 DMS（Dms）。两者方法一致，服务层不关心是哪个。

真实接口（来自 HAR「重派指令_log.har」，未在本控制台用真实账号联调）：
  查询  POST /ops/centerStore/findStockArticleWaybillList
        {noType:1, noList:[运单号], timeType:1, beginTime, endTime, pageNum, pageSize}
  指令  POST /ops/centerStore/giveAnOrder  {idList:["<id>"], command:2}
  撤回  POST /ops/centerStore/cancelAnOrder {idList:["<id>"]}   （HAR「撤回指令_log.har」：成功后列表里 handleCommand* 全部清空）
"""
from __future__ import annotations

import copy
import datetime
from typing import Dict, List

from ...core.dms import DmsGateway
from ...core.parse import chunks
from .models import StockItem

COMMANDS = {2: "重派"}          # 只有「重派」从抓包确认过；退回客户/销毁等的指令码还没抓到
QUERY_CHUNK = 50                 # 一次最多给 DMS 多少个运单号
PAGE_SIZE = 10                   # 与抓包一致；更大的 pageSize 是否被接受未验证
MAX_PAGES = 30


def _map(it: dict) -> StockItem:
    return StockItem(
        id=str(it["id"]), waybill_no=it.get("waybillNo", ""), status_name=it.get("expressStatusName") or "",
        station=it.get("stationName"), center=it.get("transitCenterName"), storage_no=it.get("storageNo"),
        problem_name=it.get("problemName"), command=it.get("handleCommand"), command_name=it.get("handleCommandName"),
        command_by=it.get("handleCommandByName"), command_time=it.get("handleCommandTime"),
        return_time=it.get("returnTransitTime"), contact=it.get("contactRecipientString"),
        feedback=it.get("recipientFeedbackString"), customer=it.get("customerName"))


class DmsStock:
    def __init__(self, gw: DmsGateway):
        self.gw = gw

    def list_stock(self, waybill_nos: List[str], days: int = 30) -> List[StockItem]:
        end = datetime.date.today()
        begin = end - datetime.timedelta(days=days)          # 抓包里页面默认查近 30 天
        out: List[StockItem] = []
        seen = set()
        for group in chunks(waybill_nos, QUERY_CHUNK):       # 分批查，避免一次塞太多被 DMS 截断
            for page in range(1, MAX_PAGES + 1):
                data = self.gw.data("POST", "/ops/centerStore/findStockArticleWaybillList", {
                    "noType": 1, "noList": group, "timeType": 1,
                    "beginTime": f"{begin} 00:00:00", "endTime": f"{end} 23:59:59",
                    "pageNum": page, "pageSize": PAGE_SIZE})
                for it in data.get("list") or []:
                    if str(it["id"]) not in seen:
                        seen.add(str(it["id"]))
                        out.append(_map(it))
                if page >= int(data.get("pages") or 0):
                    break
        return out

    def give_order(self, ids: List[str], command: int, operator: str) -> Dict[str, str]:
        self.gw.call("POST", "/ops/centerStore/giveAnOrder", {"idList": ids, "command": command})
        return {i: "成功" for i in ids}                   # DMS 只返回整体结果；可重新查询核对「当前指令」

    def cancel_order(self, ids: List[str], operator: str) -> Dict[str, str]:
        self.gw.call("POST", "/ops/centerStore/cancelAnOrder", {"idList": ids})
        return {i: "成功" for i in ids}


def _seed() -> Dict[str, StockItem]:
    rows = [("地址错误/不详", "上架", None), ("无法进入", "上架", None), ("商业地址关门", "上架", None),
            ("收件人拒收", "上架", None), ("地址错误/不详", "上架", 2), ("破损件", "上架", None)]
    out = {}
    for i, (prob, st, cmd) in enumerate(rows):
        sid = str(18490000 + i)
        out[sid] = StockItem(id=sid, waybill_no=f"GFUS0100000001{i:04d}", status_name=st, station="DAY-YON",
                             center="DAY01", storage_no=f"DAY-1-1-{i + 1}", problem_name=prob, command=cmd,
                             command_name=COMMANDS.get(cmd) if cmd else None,
                             command_by="演示用户" if cmd else None, command_time="12/17/2026 08:59" if cmd else None,
                             return_time=f"12/17/2026 08:{10 + i}", contact="未联系", feedback="未反馈", customer="演示客户")
    return out


class MockStock:
    def __init__(self):
        self.items = _seed()

    def list_stock(self, waybill_nos: List[str], days: int = 30) -> List[StockItem]:
        return [copy.deepcopy(x) for x in self.items.values() if not waybill_nos or x.waybill_no in waybill_nos]

    def give_order(self, ids: List[str], command: int, operator: str) -> Dict[str, str]:
        out = {}
        for i in ids:
            x = self.items.get(i)
            if not x:
                out[i] = "失败：库内件不存在"
            elif x.command == command:
                out[i] = f"失败：已经是「{COMMANDS[command]}」指令"
            else:
                x.command, x.command_name, x.command_by = command, COMMANDS[command], operator
                x.command_time = datetime.datetime.now().strftime("%m/%d/%Y %H:%M")
                out[i] = "成功"
        return out

    def cancel_order(self, ids: List[str], operator: str) -> Dict[str, str]:
        out = {}
        for i in ids:
            x = self.items.get(i)
            if not x:
                out[i] = "失败：库内件不存在"
            elif not x.command:
                out[i] = "失败：没有可撤回的指令"
            else:
                x.command = x.command_name = x.command_by = x.command_time = None
                out[i] = "成功"
        return out
