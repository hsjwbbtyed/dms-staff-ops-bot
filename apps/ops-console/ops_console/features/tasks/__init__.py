"""派送任务列表：查询、编辑派送方/预分快递员、合并、确认、推送、撤回。目前只有演示数据。"""
from ...core.registry import Feature
from .api import build

FEATURE = Feature(
    id="tasks",
    title="派送任务列表",
    nav=[("gofo-site", "站点系统"), ("dispatch", "派送管理"), ("taskList", "派送任务列表")],
    build=build,
    route_known=False,           # 页面真实路由还没拿到，中间这级是暂定分组
)
