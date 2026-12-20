"""统一的错误 → HTTP 状态码映射。各功能模块的路由都用 guard() 包一层。"""
from fastapi import HTTPException

from app.core.dms import DmsAuthError, DmsError, DmsRateLimited


class BusinessError(Exception):
    """校验没通过（用户可以改正的错误），返回 400。"""


def guard(fn, *a, **kw):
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
