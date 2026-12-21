"""把当前 DMS 账号能看到的整棵菜单打印出来（只读，一次 GET），用来做「还有哪些功能没替换」的清单。

用法（在服务器上，凭证沿用运营台的环境变量）：
    cd ~/dms-src/apps/dms-customization
    set -a; . ~/.config/ops-console/console.env; set +a
    PYTHONPATH=~/dms-src/packages/dms_core:. ~/dms-venv/bin/python tools/dump_dms_menu.py > ~/dms-menu.txt

接口路径 /getRouters 是按常见的 Vue 后台（若依）约定写的，还没在真实 DMS 上验证；不通的话脚本会说明，
把报错发给我，我再改成抓包里看到的那个接口。输出只有菜单名和路由，没有任何凭证。
"""
from __future__ import annotations

import sys

from ops_console.core.dms import DmsGateway


def walk(nodes, depth=0, base=""):
    for n in nodes or []:
        meta = n.get("meta") or {}
        title = meta.get("title") or n.get("name") or "?"
        path = (base.rstrip("/") + "/" + (n.get("path") or "").lstrip("/")) if not (n.get("path") or "").startswith("/") else n["path"]
        kids = n.get("children") or []
        print(f'{"  " * depth}{"▸" if kids else "·"} {title}    {path if not kids else ""}'.rstrip())
        walk(kids, depth + 1, path)


def main() -> int:
    gw = DmsGateway()
    try:
        res = gw.client.call("GET", "/getRouters")
    except Exception as e:  # noqa: BLE001
        print(f"取菜单失败：{type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        print("可能是接口路径不对，或 token 失效。到浏览器 F12 → Network 里找 DMS 加载左侧菜单时的那个请求，把它的路径告诉我。", file=sys.stderr)
        return 1
    walk(res.get("data") if isinstance(res, dict) else res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
