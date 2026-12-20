"""问题件工作台：按运单号查问题件、关单（详情 → 二级分类 → 备注）。"""
from ...core.registry import Feature
from .api import build

FEATURE = Feature(
    id="problems",
    title="问题件关单",
    nav=[("gofo-site", "站点系统"), ("problem", "问题件"), ("workbench", "问题件工作台")],
    build=build,
    menu="问题件关单",
    route_known=False,
    default_page=True,            # 批量关单最常用：打开就先进这一页（接口在 epss 服务下，页面真实路由还没拿到）
)
