from typing import Dict

from ...core import audit
from ...core.errors import BusinessError

class ProblemService:
    """问题件工作台：查询、关单。"""

    def __init__(self, backend):
        self.backend = backend

    def list_problems(self, waybill_nos=None, status_name=None, days=30):
        return self.backend.list_problems(waybill_nos, status_name, max(1, min(int(days), 365)))

    def reasons(self):
        return self.backend.list_close_reasons()

    def defaults(self):
        """一键关单用的默认原因 / 二级 / 备注；字典里找不到对应选项就不给（页面退回到弹窗）。"""
        d = self.backend.close_defaults()
        reasons = {r["key"]: r for r in self.backend.list_close_reasons()}
        r = reasons.get((d or {}).get("reason"))
        if not d or not r or (d.get("sub_reason") and d["sub_reason"] not in {c["key"] for c in r.get("children", [])}):
            return None
        sub = next((c for c in r.get("children", []) if c["key"] == d.get("sub_reason")), None)
        label = r["label"] + (f" / {sub['label']}" if sub else "")
        return {"reason": d["reason"], "sub_reason": d.get("sub_reason"), "remark": d.get("remark", ""), "label": label,
                "ready": bool(r.get("code")) and (not sub or bool(sub.get("code")))}

    def close(self, body, operator: str, source: str) -> Dict[str, str]:
        if not body.ids:
            raise BusinessError("请先选择问题件")
        if len(body.ids) > 200:
            raise BusinessError("一次最多关 200 单")
        remark = (body.remark or "").strip()
        if not remark:                                   # DMS 关单弹窗中备注为必填
            raise BusinessError("请填写关单备注")
        if len(remark) > 300:
            raise BusinessError("备注最多 300 字")
        reasons = {r["key"]: r for r in self.backend.list_close_reasons()}
        r = reasons.get(body.reason)
        if not r:
            raise BusinessError("请选择有效的关单原因")
        kids = {c["key"]: c for c in r.get("children", [])}
        if kids and body.sub_reason not in kids:
            raise BusinessError("请选择二级分类")
        if not kids and body.sub_reason:
            raise BusinessError("该原因没有二级分类")
        sub = kids.get(body.sub_reason)
        code, sub_code = r.get("code"), (sub.get("code") if sub else None)
        if not code or (sub and not sub_code):
            name = f"{r['label']} / {sub['label']}" if sub else r["label"]
            raise BusinessError(f"关单原因「{name}」的 DMS 编码尚未配置，请补充 data/close_reasons.json")
        result = self.backend.close_problems(body.ids, code, sub_code, remark)
        audit.write(operator, source, "close_problem", [str(i) for i in body.ids],
                    {"reason": body.reason, "sub_reason": body.sub_reason, "remark": remark}, result)
        return result
