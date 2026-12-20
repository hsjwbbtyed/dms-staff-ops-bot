"""后台上传与媒体处理。

流程：前端 init（拿直传地址）→ 浏览器直接 PUT 文件（S3 预签名 / 本地接口）→ complete（校验、取页数时长、视频转码）。
- 图文只收 PDF（PPT 等需先转 PDF）；视频收 mp4/mov/m4v/webm/mkv；封面收 jpg/png/webp。
- 本地模式：上传的视频在后台线程里用 ffmpeg 转成 HLS（6 秒一段），完成后课程自动改用 HLS。
- S3 模式：不在本服务里转码（1 GB 文件来回下载不划算）。请先用 tools/transcode_hls.sh 切片上传，
  或接 AWS MediaConvert；未转码时按 MP4 播放（需 faststart，S3 预签名支持 Range 边下边播）。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import subprocess
import threading
import uuid

from ..db import DB
from ..storage import LocalStorage, Storage
from .progress import now

KINDS = {
    "cover": {"exts": {".jpg", ".jpeg", ".png", ".webp"}, "max_mb": 10},
    "pdf": {"exts": {".pdf"}, "max_mb": 300},
    "video": {"exts": {".mp4", ".mov", ".m4v", ".webm", ".mkv"}, "max_mb": 5 * 1024},
}
CONTENT_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
                 ".pdf": "application/pdf", ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4",
                 ".webm": "video/webm", ".mkv": "video/x-matroska"}


class MediaError(ValueError):
    pass


def check_upload(kind: str, filename: str, size: int) -> str:
    if kind not in KINDS:
        raise MediaError("未知的文件用途")
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in KINDS[kind]["exts"]:
        hint = "图文类只支持 PDF，PPT/Word 请先导出为 PDF 再上传" if kind == "pdf" else "格式不支持"
        raise MediaError(f"{hint}（允许：{'、'.join(sorted(KINDS[kind]['exts']))}）")
    if size and size > KINDS[kind]["max_mb"] * 1024 * 1024:
        raise MediaError(f"文件太大（上限 {KINDS[kind]['max_mb']} MB）")
    return ext


def pdf_pages(path: str) -> int | None:
    try:
        from pypdf import PdfReader                       # 可选依赖
        return len(PdfReader(path).pages)
    except Exception:
        pass
    try:                                                  # 兜底：数 /Type /Page
        with open(path, "rb") as f:
            data = f.read()
        if not data.startswith(b"%PDF"):
            return None
        n = len(re.findall(rb"/Type\s*/Page(?!s)", data))
        return n or None
    except OSError:
        return None


def probe_duration(path: str) -> int | None:
    if not shutil.which("ffprobe"):
        return None
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    try:
        return int(float(r.stdout.strip()))
    except ValueError:
        return None


class MediaService:
    def __init__(self, db: DB, storage: Storage):
        self.db, self.storage = db, storage

    def init_upload(self, kind: str, filename: str, size: int) -> dict:
        ext = check_upload(kind, filename, size)
        key = f"uploads/{kind}/{datetime.date.today():%Y%m%d}/{uuid.uuid4().hex}{ext}"
        return {"key": key, **self.storage.put_target(key, CONTENT_TYPES.get(ext, "application/octet-stream"))}

    def complete(self, kind: str, key: str, hint_pages: int | None = None, hint_duration: int | None = None) -> dict:
        """上传完成：校验文件，返回 {key, url, pages, duration_s, processing}。"""
        check_upload(kind, key, 0)
        if not key.startswith(f"uploads/{kind}/") or not self.storage.exists(key):
            raise MediaError("文件没有上传成功，请重试")
        out = {"key": key, "url": self.storage.url(key), "pages": hint_pages, "duration_s": hint_duration, "processing": ""}
        if isinstance(self.storage, LocalStorage):
            path = self.storage.path(key)
            if kind == "pdf":
                out["pages"] = pdf_pages(path) or hint_pages
                if out["pages"] is None:
                    raise MediaError("不是有效的 PDF 文件")
            elif kind == "video":
                out["duration_s"] = probe_duration(path) or hint_duration
                if shutil.which("ffmpeg"):
                    self._start_hls(key, path, out["duration_s"])
                    out["processing"] = "transcoding"
        elif kind == "video":
            out["processing"] = "not_transcoded"            # S3：见模块说明
        return out

    # ---------- 本地 HLS 转码 ----------
    def _start_hls(self, key: str, path: str, duration: int | None):
        hls_key = f"video/hls/{os.path.splitext(os.path.basename(key))[0]}/index.m3u8"
        self.db.x("INSERT OR REPLACE INTO media_jobs(src_key,kind,status,result_key,duration_s,updated_at) VALUES(?,?,?,?,?,?)",
                  (key, "video", "running", hls_key, duration, now()))
        threading.Thread(target=self._run_hls, args=(key, path, hls_key), daemon=True).start()

    def _run_hls(self, key: str, path: str, hls_key: str):
        out_dir = os.path.dirname(self.storage.path(hls_key))
        os.makedirs(out_dir, exist_ok=True)
        r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                            "-vf", "scale='min(1280,iw)':-2", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0",
                            "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                            "-hls_time", "6", "-hls_playlist_type", "vod",
                            "-hls_segment_filename", os.path.join(out_dir, "seg_%04d.ts"), os.path.join(out_dir, "index.m3u8")],
                           capture_output=True, text=True)
        if r.returncode == 0:
            self.db.x("UPDATE media_jobs SET status='done', updated_at=? WHERE src_key=?", (now(), key))
            self.db.x("UPDATE course_i18n SET asset_key=?, processing='' WHERE asset_key=?", (hls_key, key))
        else:
            err = (r.stderr or "")[-500:]
            self.db.x("UPDATE media_jobs SET status='failed', error=?, updated_at=? WHERE src_key=?", (err, now(), key))
            self.db.x("UPDATE course_i18n SET processing='failed' WHERE asset_key=?", (key,))

    def resolve(self, key: str | None) -> tuple[str | None, str]:
        """保存课程时：如果这个视频已经转好 HLS，直接换成 HLS 地址。返回 (asset_key, processing)。"""
        if not key:
            return key, ""
        j = self.db.one("SELECT status, result_key FROM media_jobs WHERE src_key=?", (key,))
        if j is None:
            return key, ""
        if j["status"] == "done":
            return j["result_key"], ""
        return key, "transcoding" if j["status"] == "running" else "failed"

    def job(self, key: str) -> dict | None:
        j = self.db.one("SELECT * FROM media_jobs WHERE src_key=?", (key,))
        return dict(j) if j else None

    @staticmethod
    def dumps(x) -> str:
        return json.dumps(x, ensure_ascii=False)
