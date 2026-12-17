"""多语言：中 / 英 / 西。用户选哪种语言就展示哪种；该语言没有内容时按 zh → en 回退。"""
LANGS = ["zh", "en", "es"]
FALLBACK = ["zh", "en", "es"]

STATUS_LABEL = {
    "todo": {"zh": "待学习", "en": "To do", "es": "Pendiente"},
    "in_progress": {"zh": "学习中", "en": "In progress", "es": "En curso"},
    "done": {"zh": "已完成", "en": "Completed", "es": "Completado"},
}
KIND_LABEL = {
    "video": {"zh": "视频", "en": "Video", "es": "Video"},
    "pdf": {"zh": "图文", "en": "PDF", "es": "PDF"},
    "link": {"zh": "外部链接", "en": "External link", "es": "Enlace externo"},
}


def norm(lang: str | None) -> str:
    return lang if lang in LANGS else "zh"


def pick(d: dict, lang: str) -> str:
    """从 {"zh":..,"en":..} 里取指定语言，缺了就回退。"""
    for lg in [lang, *FALLBACK]:
        if d.get(lg):
            return d[lg]
    return ""
