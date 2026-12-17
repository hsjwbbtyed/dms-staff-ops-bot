"""退回站点管理：查询库内件、下达处理指令（目前只接了「重派」）。

DMS 页面路由 /gofo-ops/StationScanning/centerReturn/ReturnSiteManage（来自 HAR 里的页面地址）。
"""
from ...core.registry import Feature
from .api import build

FEATURE = Feature(
    id="redelivery",
    title="退回站点管理 · 下达指令",
    nav=[("gofo-ops", "运营系统"), ("StationScanning", "站点扫描"), ("centerReturn", "中心退件"),
         ("ReturnSiteManage", "退回站点管理")],
    build=build,
    names_verified=False,        # 路由段来自真实地址；中文名是按路由翻译的，待和 DMS 菜单核对
)
