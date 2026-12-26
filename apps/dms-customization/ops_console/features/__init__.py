"""在这里登记所有功能模块（顺序 = 导航顺序）。加功能：新建 features/<名字>/ 并在下面加一行。"""
from ..core.registry import Feature
from . import audit, problems, redelivery, tasks, track

PLACEHOLDERS = [
    # 只占位、还没做的页面。路由来自真实 DMS 地址的才写 route_known=True。
    Feature(id="site-dashboard", title="站点看板",
            nav=[("gofo-site", "站点系统"), ("report", "报表"), ("reportCenter", "报表中心"), ("siteDashboardV2", "站点看板")]),
]

ALL = [redelivery.FEATURE, problems.FEATURE, track.FEATURE, tasks.FEATURE, *PLACEHOLDERS, audit.FEATURE]
