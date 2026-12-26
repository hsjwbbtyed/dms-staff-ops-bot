"""运单轨迹：按运单号查完整轨迹（只读，不写 DMS，不写审计）。"""
from ...core.registry import Feature
from .api import build

FEATURE = Feature(
    id="track",
    title="运单轨迹",
    nav=[("gofo-ops", "运单"), ("track", "运单轨迹")],
    menu="运单轨迹",
    build=build,
    route_known=False,           # DMS 里的页面路由还没拿到；接口来自 HAR「运单轨迹_查询_log.har」
)
