"""生成演示用的 PDF 和 HLS 视频到 backend/media（不入库，按需重新生成）。

  python apps/learning-center/tools/make_demo_media.py

视频：ffmpeg 生成 60 秒测试画面，切成 6 秒一段的 HLS（真实大视频用 transcode_hls.sh）。
PDF：reportlab 按课程生成中/英/西三个语言版本，页数与种子数据一致。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from lc.seed import COURSES, DEMO_VIDEO_S  # noqa: E402

MEDIA = ROOT / "backend" / "media"


def make_video():
    out = MEDIA / "video" / "demo"
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate=30:duration={DEMO_VIDEO_S}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={DEMO_VIDEO_S}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p",
                    "-g", "60", "-c:a", "aac", "-b:a", "96k",
                    "-hls_time", "6", "-hls_playlist_type", "vod", "-hls_segment_filename", str(out / "seg_%03d.ts"),
                    str(out / "index.m3u8")], check=True)
    print("video ->", out)


def make_pdfs():
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    for (code, _c, kind, ver, _req, _new, _mins, _tags, t_zh, t_en, t_es, _sm, _src, _url, pages) in COURSES:
        if kind != "pdf":
            continue
        for lang, title in (("zh", t_zh), ("en", t_en), ("es", t_es)):
            path = MEDIA / "pdf" / code / f"{lang}.pdf"
            path.parent.mkdir(parents=True, exist_ok=True)
            c = canvas.Canvas(str(path), pagesize=A4)
            w, h = A4
            for p in range(1, pages + 1):
                c.setFont("STSong-Light", 22)
                c.drawString(60, h - 100, title)
                c.setFont("STSong-Light", 13)
                c.drawString(60, h - 130, f"{ver} · {lang.upper()} · 演示内容 Demo · {p}/{pages}")
                c.setFont("STSong-Light", 80)
                c.drawCentredString(w / 2, h / 2, f"{p} / {pages}")
                c.showPage()
            c.save()
    print("pdf ->", MEDIA / "pdf")


if __name__ == "__main__":
    make_video()
    make_pdfs()
