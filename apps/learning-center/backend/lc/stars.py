"""Local preview for the multilingual course. No changes to an existing course."""
from pathlib import Path
from datetime import datetime, timezone
from .db import DB

TRANSLATIONS = {
    "zh": ("视频播放示例", "练习切换语言和继续播放。"),
    "en": ("Sample video", "Practice switching languages and resuming playback."),
    "es": ("Video de ejemplo", "Practica cambiar de idioma y reanudar la reproducción."),
}


def add_local_preview(db: DB, folder: str):
    key = "driver-stars-review-v1"
    cat = db.one("SELECT id FROM categories WHERE code='rewards-points'")
    if not cat or db.one("SELECT id FROM courses WHERE code=?", (key,)):
        return
    if not all((Path(folder) / "stars" / f"{l}.mp4").is_file() for l in TRANSLATIONS):
        return
    stamp = datetime.now(timezone.utc).isoformat()
    with db.lock, db.conn:
        cursor = db.conn.execute("""INSERT INTO courses(code,category_id,kind,version,required,is_new,
            published_at,cover_key,est_minutes,audience,sort,published,downloadable,created_at,updated_at)
            VALUES(?,?,'video','v1 · Preview',0,1,?,'stars/cover.jpg',4,'driver',-1,1,0,?,?)""",
            (key, cat["id"], stamp, stamp, stamp))
        for lang,(title, summary) in TRANSLATIONS.items():
            db.conn.execute("""INSERT INTO course_i18n(course_id,lang,title,summary,source,asset_key,duration_s,machine_translated)
                VALUES (?,?,?,?,'GOFO',?,217,?)""",
                (cursor.lastrowid, lang, title, summary, f"stars/{lang}.mp4", int(lang == "es")))
