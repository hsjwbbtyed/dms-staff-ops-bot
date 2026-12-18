"""派送任务列表 (read-only). Endpoints from `按运单号查...history.har`:
  POST /task-service/admin/b3/apple/hubAssignTask/pageList?pageNum&pageSize   list tasks
  POST /task-service/admin/b3/apple/hubAssignTaskLog/pageList                 task operation log
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from libs.dms_common import DmsClient

LIST_PATH = "/task-service/admin/b3/apple/hubAssignTask/pageList"
LOG_PATH = "/task-service/admin/b3/apple/hubAssignTaskLog/pageList"


@dataclass(frozen=True)
class Task:
    task_no: str
    parent_task_no: str | None
    status: int | None
    status_name: str
    plan_status_name: str
    waybill_count: int
    received_count: int
    unclaimed_count: int
    area_name: str
    delivery: str          # 站点
    driver_name: str | None
    transfer_center: str
    updated_by: str | None
    updated_at: str | None


@dataclass(frozen=True)
class TaskLog:
    task_no: str
    operation: str         # e.g. 撤销
    content: str
    operator: str | None
    time: str


def _task(r: dict) -> Task:
    return Task(task_no=r["taskNo"], parent_task_no=r.get("parentTaskNo"),
                status=r.get("taskStatus"), status_name=r.get("taskStatusName") or "",
                plan_status_name=r.get("planStatusName") or "",
                waybill_count=r.get("waybillCount") or 0, received_count=r.get("receivedCount") or 0,
                unclaimed_count=r.get("unclaimedCount") or 0, area_name=r.get("areaName") or "",
                delivery=r.get("delivery") or "", driver_name=r.get("driverName"),
                transfer_center=r.get("transferCenter") or "", updated_by=r.get("updateByName"),
                updated_at=r.get("updateByTime"))


def list_tasks_by_waybill(c: DmsClient, waybill_no: str, *, transfer_center_ids: list[int] | None = None,
                          page_size: int = 50) -> list[Task]:
    """numberType "1" = search by waybill number (as in the HAR).

    The browser sends the user's whole permitted `transferCenterIdSet`; we only send it
    when given (whether the server requires it is unverified).
    """
    body: dict = {"numberType": "1", "taskStatus": [], "planStatus": [],
                  "waybillNoStr": waybill_no.strip(), "areaIdList": [], "driverIdList": []}
    if transfer_center_ids:
        body["transferCenterIdSet"] = transfer_center_ids
    data = c.post(LIST_PATH, body, params={"pageNum": 1, "pageSize": page_size})
    return [_task(r) for r in data.get("rows") or []]


def task_logs(c: DmsClient, task_nos: list[str], day: date) -> list[TaskLog]:
    """`operationTimeStr` is a date (the HAR used the query day)."""
    if not task_nos:
        return []
    data = c.post(LOG_PATH, {"operationTimeStr": day.isoformat(), "taskNoList": task_nos},
                  params={"pageNum": 1, "pageSize": 50})
    return [TaskLog(task_no=r["taskNo"], operation=r.get("operationType") or "",
                    content=r.get("content") or "", operator=r.get("createByName"),
                    time=r.get("createTime") or "") for r in data.get("rows") or []]


def format_tasks(tasks: list[Task], logs: list[TaskLog] | None = None) -> str:
    if not tasks:
        return "没有找到该运单所在的派送任务。"
    by_task: dict[str, list[TaskLog]] = {}
    for l in logs or []:
        by_task.setdefault(l.task_no, []).append(l)
    out = []
    for t in tasks:
        out.append(f"{t.task_no}｜{t.status_name}｜{t.delivery} {t.area_name}｜司机 {t.driver_name or '未分配'}｜"
                   f"运单 {t.waybill_count}（已领 {t.received_count}/未领 {t.unclaimed_count}）｜更新 {t.updated_at or '-'} {t.updated_by or ''}")
        for l in by_task.get(t.task_no, []):
            out.append(f"   └ {l.time} {l.operator or '-'}：{l.operation} {l.content}")
    return "\n".join(out)
