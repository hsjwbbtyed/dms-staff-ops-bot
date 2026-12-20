"""功能模块注册表 + 按 DMS 菜单层级生成导航。

每个功能模块（ops_console/features/<名字>/）导出一个 FEATURE：
  - nav：在 DMS 里的层级 [(路由段, 中文名), ...]，最后一级是页面
  - build(mode, gateway) -> APIRouter：这个功能的后端路由；None 表示只占位、还没做
前端对应 frontend/modules/<名字>.js，用同一个 id 注册。加功能 = 加一个文件夹 + 一个 js 文件 + 在
features/__init__.py 里登记一行，不用改别的模块。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from fastapi import APIRouter


@dataclass
class Feature:
    id: str
    title: str
    nav: List[Tuple[str, str]]                       # DMS 层级：(路由段, 中文名)
    build: Optional[Callable[..., APIRouter]] = None  # None = 占位
    names_verified: bool = False                     # 中文名是否已和 DMS 菜单核对过
    route_known: bool = True                         # 路由段是否来自真实 DMS 地址（否则是暂定分组）
    menu: str = ""                                   # 侧边栏上显示的名字（平铺，不按 DMS 层级折叠）；空 = 用 nav 最后一级
    default_page: bool = False                       # 打开站点时先进这一页
    notes: List[str] = field(default_factory=list)

    @property
    def implemented(self) -> bool:
        return self.build is not None

    @property
    def dms_route(self) -> str:
        return "/" + "/".join(code for code, _ in self.nav) if self.route_known else ""


def nav_tree(features: List[Feature]) -> list:
    """把各功能的层级合并成一棵树：[{code,label,children:[...]}]；叶子带 feature 信息。"""
    root: list = []
    for f in features:
        level = root
        for depth, (code, label) in enumerate(f.nav):
            last = depth == len(f.nav) - 1
            node = next((n for n in level if n["code"] == code and "feature" not in n), None) if not last else None
            if node is None:
                node = {"code": code, "label": label}
                if last:
                    node.update(feature=f.id, title=f.title, implemented=f.implemented,
                                names_verified=f.names_verified, menu=f.menu or f.nav[-1][1], dms_route=f.dms_route, default=f.default_page,
                                path=[lbl for _, lbl in f.nav])
                else:
                    node["children"] = []
                level.append(node)
            if not last:
                level = node["children"]
    return root
