"""dms_core —— 所有应用共用的 DMS 接入层（鉴权、token 续期、限流重试、手机号匹配、查询函数）。

应用只 import 这个包，不要各自再写一份 DMS 客户端。
"""
from .client import *  # noqa: F401,F403
from .client import DmsAuthError, DmsClient, DmsError, DmsRateLimited  # noqa: F401
from .settings import DmsSettings, build_token_provider  # noqa: F401
