"""Temp-worker ("虚拟号") provisioning: parse the request, build the form card, resolve menus.

Request example (free text):
    IT同事帮忙开一个DEN01 的虚拟号，功能需要"站点签入","签到签退","退回站点","扫描查单","重派扫描","上架"

The text only *pre-fills* the form; the requester reviews/edits it and submits the card.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Which DMS menu tab the permissions live in (菜单分配 dialog -> "站点PDA").
PDA_TAB = "站点PDA"

# Option key -> (label shown on the form, [menu node names to tick in the PDA tree]).
# Node names are matched against the tree returned by DMS, so only the *names* matter here.
# "签到签退" expands to both 司机签到 and 司机签退; "扫描查单" is the 查单 node.
PERMISSIONS: dict[str, tuple[str, list[str]]] = {
    "站点签入": ("站点签入", ["站点签入"]),
    "签到签退": ("签到签退", ["司机签到", "司机签退"]),
    "退回站点": ("退回站点", ["退回站点"]),
    "扫描查单": ("扫描查单", ["查单"]),
    "重派扫描": ("重派扫描", ["重派扫描"]),
    "上架": ("上架", ["上架"]),
}

# Extra spellings people use in chat -> option key.
_ALIASES: dict[str, str] = {
    "站点签入": "站点签入", "签入": "站点签入",
    "签到签退": "签到签退", "司机签到": "签到签退", "司机签退": "签到签退", "签到": "签到签退",
    "退回站点": "退回站点", "退回": "退回站点",
    "扫描查单": "扫描查单", "查单": "扫描查单",
    "重派扫描": "重派扫描", "重派": "重派扫描",
    "上架": "上架",
}

TRIGGERS = ("开号", "虚拟号", "新增临时工", "临时工", "开通账号", "开一个账号", "开个账号")

_STATION = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{3}\d{2})(?![A-Za-z0-9])")


@dataclass
class ProvisionRequest:
    station: str = ""
    permissions: list[str] = field(default_factory=list)   # option keys, PERMISSIONS order
    phone: str = ""


def is_provision_request(text: str) -> bool:
    return any(t in text for t in TRIGGERS)


def parse_request(text: str, phone: str | None = None) -> ProvisionRequest:
    m = _STATION.search(text)
    found: set[str] = set()
    # longest alias first so "司机签到" isn't shadowed by "签到" etc. (all map to one key anyway)
    for alias in sorted(_ALIASES, key=len, reverse=True):
        if alias in text:
            found.add(_ALIASES[alias])
    return ProvisionRequest(station=m.group(1).upper() if m else "",
                            permissions=[k for k in PERMISSIONS if k in found],
                            phone=phone or "")


# ---------------------------------------------------------------- menu tree resolution
def resolve_menus(tree: list[dict], perm_keys: list[str]) -> tuple[list, list, list[str]]:
    """Map chosen permissions onto a menu tree.

    `tree` is a list of nodes {"id", "label", "children": [...]}.
    Returns (checked_ids, half_checked_parent_ids, missing_names).
    Parents of ticked nodes are "half checked" (the ■ in the dialog), as the UI does.
    """
    wanted = {n for k in perm_keys for n in PERMISSIONS[k][1]}
    checked: list = []
    half: list = []
    seen: set[str] = set()

    def walk(nodes: list[dict], parents: list) -> None:
        for n in nodes:
            label = n.get("label") or n.get("menuName") or ""
            kids = n.get("children") or []
            if label in wanted and not kids:
                checked.append(n["id"])
                seen.add(label)
                for p in parents:
                    if p not in half:
                        half.append(p)
            walk(kids, parents + [n["id"]])

    walk(tree, [])
    return checked, half, sorted(wanted - seen)


# ---------------------------------------------------------------- form card
def provision_card(req: ProvisionRequest, requester: str) -> dict:
    perm_options = [{"text": {"tag": "plain_text", "content": label}, "value": key}
                    for key, (label, _) in PERMISSIONS.items()]
    form = {"tag": "form", "name": "provision_form", "elements": [
        {"tag": "input", "name": "name", "required": True, "label": {"tag": "plain_text", "content": "姓名"},
         "placeholder": {"tag": "plain_text", "content": "例如：DEN01 Virtual 1"},
         "default_value": f"{req.station} Virtual" if req.station else ""},
        {"tag": "input", "name": "phone", "required": True, "label": {"tag": "plain_text", "content": "手机号（唯一，用于检索）"},
         "default_value": req.phone},
        {"tag": "input", "name": "org", "required": True, "label": {"tag": "plain_text", "content": "所属组织/站点"},
         "default_value": req.station},
        {"tag": "multi_select_static", "name": "perms", "required": True,
         "placeholder": {"tag": "plain_text", "content": "站点PDA 权限"},
         "options": perm_options, "selected_values": req.permissions},
        {"tag": "button", "name": "submit", "action_type": "form_submit", "type": "primary",
         "text": {"tag": "plain_text", "content": "创建临时工并分配权限"},
         "value": {"act": "provision", "requester": requester}},
    ]}
    return {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": "新增临时工（虚拟号）"}, "template": "blue"},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content":
                          "请核对信息后提交。账号密码将发送到**你本人**的企业邮箱。"}}, form]}
