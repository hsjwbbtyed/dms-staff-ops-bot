"""重派指令 (center-store waybill command "重派").

Endpoints (from `重派指令_log.har`, not guessed):
  POST /ops/centerStore/findStockArticleWaybillList   find stock rows by waybill (gives the stock `id`)
  POST /ops/centerStore/giveAnOrder  {"idList": [<stock id>], "command": 2}   issue the command
After a successful call the row's `handleCommand` becomes 2 / `handleCommandName` "重派".

Write safety: `reassign()` is dry-run by default, refuses ambiguous/unknown cases, and re-reads the
row afterwards to verify the command really took effect.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from libs.dms_common import DmsClient

FIND_PATH = "/ops/centerStore/findStockArticleWaybillList"
GIVE_PATH = "/ops/centerStore/giveAnOrder"
COMMAND_REASSIGN = 2        # 重派 (seen in HAR: command=2 -> handleCommandName "重派")
NO_TYPE_WAYBILL = 1         # noType 1 = waybill number (as in the HAR)
LOOKBACK_DAYS = 30          # HAR used a 30-day window, timeType 1


class ReassignError(Exception):
    pass


@dataclass(frozen=True)
class StockItem:
    id: str                  # stock row id, required by giveAnOrder
    waybill_no: str
    status: int | None
    status_name: str
    station: str
    transit_center: str
    storage_no: str | None
    problem_name: str | None
    handle_command: int | None
    handle_command_name: str | None
    handle_by: str | None
    handle_time: str | None


def _item(r: dict) -> StockItem:
    return StockItem(id=str(r["id"]), waybill_no=r["waybillNo"], status=r.get("expressStatus"),
                     status_name=r.get("expressStatusName") or "", station=r.get("stationName") or "",
                     transit_center=r.get("transitCenterName") or "", storage_no=r.get("storageNo"),
                     problem_name=r.get("problemName"), handle_command=r.get("handleCommand"),
                     handle_command_name=r.get("handleCommandName"),
                     handle_by=r.get("handleCommandByName"), handle_time=r.get("handleCommandTime"))


def find_stock(c: DmsClient, waybill_no: str, today: date | None = None) -> list[StockItem]:
    today = today or date.today()
    begin = today - timedelta(days=LOOKBACK_DAYS)
    data = c.post(FIND_PATH, {"noType": NO_TYPE_WAYBILL, "noList": [waybill_no.strip()], "timeType": 1,
                              "beginTime": f"{begin.isoformat()} 00:00:00",
                              "endTime": f"{today.isoformat()} 23:59:59", "pageNum": 1, "pageSize": 10})
    return [_item(r) for r in (data.get("data") or {}).get("list") or []]


def describe(item: StockItem) -> str:
    cmd = f"{item.handle_command_name}（{item.handle_by or '-'} {item.handle_time or ''}）" \
        if item.handle_command else "无"
    return (f"{item.waybill_no}｜{item.status_name}｜{item.transit_center}/{item.station}｜库位 {item.storage_no or '-'}"
            f"｜问题 {item.problem_name or '-'}｜当前指令：{cmd}")


def preview(items: list[StockItem]) -> str:
    """Text for the confirmation card. Raises if nothing sensible can be done."""
    if not items:
        raise ReassignError("库存里没有找到该运单（只查最近 30 天）。")
    if len(items) > 1:
        raise ReassignError("该运单匹配到多条库存记录，请人工处理：\n" + "\n".join(describe(i) for i in items))
    item = items[0]
    if item.handle_command == COMMAND_REASSIGN:
        raise ReassignError("该运单已经是“重派”指令，无需重复操作。\n" + describe(item))
    return describe(item) + "\n→ 将下发指令：重派"


def reassign(c: DmsClient, waybill_no: str, *, dry_run: bool = True, today: date | None = None) -> str:
    """Issue 重派 for one waybill. Returns a human-readable result. dry_run=True never writes."""
    items = find_stock(c, waybill_no, today)
    text = preview(items)             # raises ReassignError on 0 / many / already reassigned
    if dry_run:
        return "【预览，未执行】\n" + text
    item = items[0]
    c.post(GIVE_PATH, {"idList": [item.id], "command": COMMAND_REASSIGN})
    after = find_stock(c, waybill_no, today)
    if len(after) == 1 and after[0].handle_command == COMMAND_REASSIGN:
        return "已下发重派。\n" + describe(after[0])
    raise ReassignError("已调用接口，但回查没有看到“重派”指令，请到 DMS 核对。\n" +
                        "\n".join(describe(i) for i in after))
