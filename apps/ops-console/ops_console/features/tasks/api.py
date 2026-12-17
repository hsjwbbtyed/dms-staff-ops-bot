from fastapi import APIRouter, Header

from ...core.errors import guard
from .backend import DmsTasks, MockTasks
from .models import ActionIn, EditIn
from .service import TaskService

STATIONS = ["CNO01"]                              # 演示用；接真实 DMS 后改为按权限读取
STATUSES = ["待确认", "已确认", "已推送", "已撤回"]


def build(mode: str, gateway=None) -> APIRouter:
    svc = TaskService(DmsTasks(gateway) if mode == "dms" else MockTasks())
    r = APIRouter(prefix="/api/tasks", tags=["派送任务列表"])

    @r.get("/meta")
    def meta():
        return {"stations": STATIONS, "statuses": STATUSES}

    @r.get("")
    def list_tasks(station: str = None, status: str = None, dispatcher: str = None, keyword: str = None):
        return guard(svc.list_tasks, station=station, status=status, dispatcher=dispatcher, keyword=keyword)

    @r.get("/options")
    def options(station: str = None):
        return guard(svc.options, station)

    @r.post("/{code}/edit")
    def edit(code: str, body: EditIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
        return guard(svc.edit, code, body, x_operator, x_source)

    @r.post("/actions/{action}")
    def action(action: str, body: ActionIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
        return guard(svc.action, action, body.ids, x_operator, x_source)

    return r
