from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import audit
from .adapters import get_adapter
from app.core.dms import DmsAuthError, DmsError, DmsRateLimited

from .models import ActionIn, CloseIn, EditIn
from .services import BusinessError, ProblemService, TaskService

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"

app = FastAPI(title="Ops Console")
adapter = get_adapter()
tasks = TaskService(adapter)
problems = ProblemService(adapter)


def _guard(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except BusinessError as e:
        raise HTTPException(400, str(e))
    except DmsAuthError as e:
        raise HTTPException(401, f"DMS 登录失效或未配置：{e.msg or e}")
    except DmsRateLimited:
        raise HTTPException(429, "DMS 提示请求频繁，请稍后再试")
    except DmsError as e:
        raise HTTPException(502, f"DMS 返回错误：{e.msg or e}")
    except NotImplementedError as e:
        raise HTTPException(501, str(e))


@app.get("/api/meta")
def meta():
    return {"adapter": adapter.name, "stations": ["CNO01"],
            "statuses": ["待确认", "已确认", "已推送", "已撤回"]}


@app.get("/api/tasks")
def list_tasks(station: str = None, status: str = None, dispatcher: str = None, keyword: str = None):
    return _guard(tasks.list_tasks, station=station, status=status, dispatcher=dispatcher, keyword=keyword)


@app.get("/api/options")
def options(station: str = None):
    return _guard(tasks.options, station)


@app.post("/api/tasks/{code}/edit")
def edit_task(code: str, body: EditIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
    return _guard(tasks.edit, code, body, x_operator, x_source)


@app.post("/api/tasks/actions/{action}")
def task_action(action: str, body: ActionIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
    return _guard(tasks.action, action, body.ids, x_operator, x_source)


@app.get("/api/problems")
def list_problems(waybills: str = None, status: str = None):
    nos = [x.strip() for x in (waybills or "").replace("\n", ",").split(",") if x.strip()] or None
    return _guard(problems.list_problems, nos, status)


@app.get("/api/close-reasons")
def close_reasons():
    return _guard(problems.reasons)


@app.post("/api/problems/close")
def close_problems(body: CloseIn, x_operator: str = Header("local"), x_source: str = Header("ui")):
    return _guard(problems.close, body, x_operator, x_source)


@app.get("/api/audit")
def get_audit(limit: int = 100):
    return audit.recent(limit)


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")
