"""演示数据：分类、标签、课程按截图录入；demo-dsp 的学习记录对应截图里的进度（6/14、必学 2/4）。
真实内容由后台上传后替换。西语标题为机翻占位（machine_translated=1），待人工校正。"""
from __future__ import annotations

import json

from .db import DB

# 培训体系草案：大类 → 子类（来自 2026-12-17 讨论的模块，命名和归属后续可在后台调整）
# (code, 上级code, 中文, 英文, 西语)
CATEGORIES = [
    ("policy", None, "公司政策", "Company policy", "Políticas de la empresa"),
    ("policy-rules", "policy", "管理办法", "Management rules", "Normas de gestión"),
    ("policy-legal", "policy", "法律合规", "Legal & compliance", "Cumplimiento legal"),
    ("policy-insurance", "policy", "保险", "Insurance", "Seguros"),
    ("dsp", None, "DSP 入驻与系统", "DSP onboarding & system", "Alta de DSP y sistema"),
    ("dsp-onboarding", "dsp", "DSP 入驻", "DSP onboarding", "Alta de DSP"),
    ("dsp-system", "dsp", "DSP 系统使用指南", "DSP system guide", "Guía del sistema DSP"),
    ("dsp-drivers", "dsp", "司机引入", "Driver recruitment", "Incorporación de conductores"),
    ("ops", None, "作业标准", "Delivery standards", "Estándares de entrega"),
    ("ops-pod", "ops", "POD 拍摄标准", "POD photo standard", "Estándar de foto POD"),
    ("ops-sla", "ops", "配送时效与考核", "SLA & assessment", "Plazos y evaluación"),
    ("ops-tips", "ops", "配送技巧", "Delivery tips", "Consejos de entrega"),
    ("ops-app", "ops", "司机端 App", "Driver app", "App del conductor"),
    ("rewards", None, "激励与星级", "Rewards & ratings", "Incentivos y calificación"),
    ("rewards-points", "rewards", "积分星级", "Points & ratings", "Puntos y calificación"),
    ("rewards-campaign", "rewards", "活动激励", "Incentive campaigns", "Campañas de incentivos"),
]
# 课程 → (子类, 受众)。受众：dsp = 车队管理者，driver = 司机，all = 都要学
PLACEMENT = {
    "dsp-signup": ("dsp-onboarding", "dsp"), "driver-onboarding-sop": ("dsp-drivers", "all"),
    "app-manual-dsp": ("dsp-system", "dsp"), "app-manual-driver": ("ops-app", "driver"),
    "route-optimization": ("ops-tips", "driver"), "peak-strategy": ("ops-tips", "dsp"),
    "pod-four-steps": ("ops-pod", "all"), "sla-kpi": ("ops-sla", "dsp"),
    "1099-compliance": ("policy-legal", "dsp"), "driver-rating-payout": ("rewards-points", "all"),
    "platform-terms": ("policy-rules", "all"), "peak-staffing": ("dsp-drivers", "dsp"),
    "vehicle-insurance": ("policy-insurance", "all"), "data-cockpit-tour": ("dsp-system", "dsp"),
}
TAGS = [("account", "开户", "Account", "Cuenta"), ("onboard", "入职", "Onboarding", "Incorporación"),
        ("ops", "操作", "Operations", "Operaciones"), ("efficiency", "效率", "Efficiency", "Eficiencia"),
        ("pod", "POD", "POD", "POD"), ("compliance", "合规", "Compliance", "Cumplimiento"),
        ("kpi", "考核", "Assessment", "Evaluación"), ("insurance", "保险", "Insurance", "Seguro"),
        ("payout", "提现", "Payout", "Retiro"), ("rule", "规则", "Rules", "Reglas"),
        ("peak", "旺季", "Peak season", "Temporada alta")]

IRS_URL = "https://www.irs.gov/businesses/small-businesses-self-employed/independent-contractor-self-employed-or-employee"
TERMS_URL = "https://www.gofo.com/us/terms-of-use"

# code, 分类, 类型, 版本, 必学, NEW, 预计分钟, 标签, 中文标题, 英文标题, 西语标题(机翻), 中文简介, 来源, 外链, 页数
COURSES = [
    ("dsp-signup", "onboarding", "pdf", "v1", 1, 0, 28, ["account"], "DSP 注册与账号开通指南", "DSP Sign-up & Account Setup Guide",
     "Guía de registro y alta de cuenta DSP", "从注册到账号开通的完整步骤。", "GOFO DSP · 新手入门", None, 6),
    ("driver-onboarding-sop", "onboarding", "video", "v1", 1, 0, 30, ["onboard"], "司机入职标准流程 SOP", "Driver Onboarding SOP",
     "SOP de incorporación de conductores", "司机从报名到上岗的标准流程。", "GOFO DSP · 新手入门", None, None),
    ("app-manual-dsp", "manual", "pdf", "v1", 0, 0, 20, ["ops"], "App 操作手册 – DSP 管理端", "App Manual – DSP Console",
     "Manual de la app – Consola DSP", "DSP 管理端各功能的操作说明。", "GOFO DSP · 操作手册", None, 10),
    ("app-manual-driver", "manual", "video", "v1", 0, 0, 25, ["ops"], "App 操作手册 – 司机端", "App Manual – Driver App",
     "Manual de la app – Conductor", "司机端 App 的日常操作。", "GOFO DSP · 操作手册", None, None),
    ("route-optimization", "delivery", "video", "v1", 0, 0, 40, ["efficiency"], "快递派送路线优化技巧", "Route Optimization Tips",
     "Consejos de optimización de rutas", "如何规划派送路线、减少空驶。", "GOFO DSP · 配送秘籍", None, None),
    ("peak-strategy", "delivery", "pdf", "v2.3", 0, 0, 15, ["efficiency"], "高峰期配送应对策略", "Peak-time Delivery Strategy",
     "Estrategia de entrega en horas pico", "高峰期的人力、路线与时效安排（原 PPT 已转为 PDF）。", "GOFO DSP · 配送秘籍", None, 8),
    ("pod-four-steps", "focus", "video", "v2", 1, 1, 15, ["pod"], "POD 拍摄合规四步法（环境/门牌/包裹/面单）",
     "POD Photo Compliance in 4 Steps", "Foto POD conforme en 4 pasos", "POD 照片必须包含的四个要素。", "GOFO DSP · 近期重点", None, None),
    ("sla-kpi", "delivery", "pdf", "v1", 0, 0, 20, ["kpi"], "配送时效与考核标准", "Delivery SLA & KPIs",
     "Plazos de entrega y KPI", "时效要求与考核指标说明。", "GOFO DSP · 配送秘籍", None, 6),
    ("1099-compliance", "legal", "link", "v2.3", 0, 0, 10, ["compliance", "insurance"], "1099 承包商合规要点",
     "1099 Contractor Compliance Essentials", "Aspectos clave de cumplimiento para contratistas 1099",
     "梳理承包商身份、合作协议、保险和记录保存的基础要点。", "外部学习资料 · 美国国税局 IRS", IRS_URL, None),
    ("driver-rating-payout", "rewards", "pdf", "v1", 0, 0, 8, ["payout"], "司机星级与提现权益说明", "Driver Rating & Payout Benefits",
     "Calificación de conductores y retiros", "星级规则与提现权益。", "GOFO DSP · 权益奖励", None, 4),
    ("platform-terms", "rules", "link", "v2.3", 0, 0, 10, ["rule"], "平台服务协议与规则解读", "Platform Terms Explained",
     "Términos de la plataforma explicados", "平台服务协议的重点条款解读。", "外部学习资料 · GOFO", TERMS_URL, None),
    ("peak-staffing", "focus", "video", "v2.3", 0, 0, 20, ["peak"], "旺季爆仓应对与临时加人流程", "Peak Overflow & Temporary Staffing",
     "Sobrecarga en temporada alta y personal temporal", "旺季爆仓时的应对和临时加人流程。", "GOFO DSP · 近期重点", None, None),
    ("vehicle-insurance", "legal", "pdf", "v1", 1, 0, 12, ["insurance"], "车辆保险与事故上报指引", "Vehicle Insurance & Accident Reporting",
     "Seguro de vehículos y reporte de accidentes", "保险要求与事故上报步骤。", "GOFO DSP · 法律法规", None, 5),
    ("data-cockpit-tour", "manual", "video", "v2.3", 0, 0, 15, ["ops"], "数据驾驶舱功能导览", "Data Cockpit Tour",
     "Recorrido por el panel de datos", "数据驾驶舱各指标的含义。", "GOFO DSP · 操作手册", None, None),
]
DEMO_VIDEO_KEY = "video/demo/index.m3u8"     # tools/make_demo_media.py 生成的 HLS 演示视频（所有视频课共用）
DEMO_VIDEO_S = 60

# demo-dsp 的记录：code -> (状态, 分钟, 完成日期)
DEMO_RECORDS = {
    "dsp-signup": ("done", 28, "2026-06-02"), "driver-onboarding-sop": ("done", 30, "2026-06-05"),
    "app-manual-dsp": ("in_progress", 12, None), "app-manual-driver": ("done", 25, "2026-06-20"),
    "route-optimization": ("done", 40, "2026-07-02"), "pod-four-steps": ("in_progress", 9, None),
    "sla-kpi": ("done", 20, "2026-08-01"), "driver-rating-payout": ("done", 8, "2026-08-18"),
    "vehicle-insurance": ("in_progress", 6, None),
}


def seed_if_empty(db: DB, user: str = "demo-dsp") -> bool:
    if db.one("SELECT 1 FROM courses"):
        return False
    j = lambda zh, en, es: json.dumps({"zh": zh, "en": en, "es": es}, ensure_ascii=False)
    for i, (code, parent, zh, en, es) in enumerate(CATEGORIES):
        pid = db.one("SELECT id FROM categories WHERE code=?", (parent,))["id"] if parent else None
        db.x("INSERT INTO categories(code,name_json,sort,parent_id) VALUES(?,?,?,?)", (code, j(zh, en, es), i, pid))
    for i, (code, zh, en, es) in enumerate(TAGS):
        db.x("INSERT INTO tags(code,name_json,sort) VALUES(?,?,?)", (code, j(zh, en, es), i))
    cat = {r["code"]: r["id"] for r in db.q("SELECT id, code FROM categories")}
    tag = {r["code"]: r["id"] for r in db.q("SELECT id, code FROM tags")}
    for i, (code, c, kind, ver, req, new, mins, tags, t_zh, t_en, t_es, sm, src, url, pages) in enumerate(COURSES):
        sub, audience = PLACEMENT[code]
        cid = db.x("""INSERT INTO courses(code,category_id,kind,required,is_new,version,published_at,est_minutes,sort,
                      audience,published,downloadable,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?,?)""",
                   (code, cat[sub], kind, req, new, ver, "2026-08-20", mins, i, audience, int(kind == "pdf"),
                    "2026-08-20T15:00:00Z", "2026-08-20T15:00:00Z"))
        for lang, title, mt in (("zh", t_zh, 0), ("en", t_en, 0), ("es", t_es, 1)):
            asset = (DEMO_VIDEO_KEY if kind == "video" else f"pdf/{code}/{lang}.pdf" if kind == "pdf" else None)
            db.x("""INSERT INTO course_i18n(course_id,lang,title,summary,source,asset_key,external_url,duration_s,pages,machine_translated)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                 (cid, lang, title, sm if lang == "zh" else "", src, asset, url,
                  DEMO_VIDEO_S if kind == "video" else None, pages, mt))
        for t in tags:
            db.x("INSERT INTO course_tags VALUES(?,?)", (cid, tag[t]))
        if code in DEMO_RECORDS:
            st, m, day = DEMO_RECORDS[code]
            done = st == "done"
            buckets = ",".join(str(b) for b in range(DEMO_VIDEO_S // 10)) if kind == "video" and done else ""
            seen = ",".join(str(p) for p in range(1, (pages or 0) + 1)) if kind == "pdf" and done else ""
            prog = 1.0 if done else (0.6 if kind == "pdf" else 0.3)
            if kind == "pdf" and not done:
                seen = ",".join(str(p) for p in range(1, max(1, round((pages or 1) * prog)) + 1))
            ts = f"{day}T15:00:00Z" if day else "2026-08-24T15:00:00Z"
            db.x("""INSERT INTO records(user_id,course_id,status,progress,watched,pages_seen,seconds,started_at,completed_at,
                    first_completed_at,last_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                 (user, cid, st, prog, buckets, seen, m * 60, ts, ts if done else None, ts if done else None, ts))
    return True
