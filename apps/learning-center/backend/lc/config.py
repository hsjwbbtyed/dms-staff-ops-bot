"""配置全部来自环境变量（不写密钥）。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _csv(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    db_path: str = str(BACKEND_DIR / "data" / "learning.db")
    storage: str = "local"                      # local | s3
    media_dir: str = str(BACKEND_DIR / "media")  # local 模式的文件目录，对外路径 /media/
    s3_bucket: str = ""
    s3_region: str = ""
    s3_prefix: str = ""                          # 桶内前缀，如 learning-center/
    sign_ttl_s: int = 3600                       # S3 预签名有效期
    cors_origins: list[str] = field(default_factory=list)
    frontend_dist: str = ""                      # 可选：后端顺带托管打包好的前端
    video_done_ratio: float = 0.9                # 视频覆盖 ≥90% 记为已完成
    video_bucket_s: int = 10                     # 视频按 10 秒一段统计覆盖，拖进度条跳过的不算
    heartbeat_cap_s: int = 60                    # 单次心跳最多计入的学习秒数
    default_user: str = "demo-dsp"               # 开发用：没有登录时的用户
    seed_demo: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=os.getenv("LC_DB", cls.db_path),
            storage=os.getenv("LC_STORAGE", "local").lower(),
            media_dir=os.getenv("LC_MEDIA_DIR", cls.media_dir),
            s3_bucket=os.getenv("LC_S3_BUCKET", ""),
            s3_region=os.getenv("LC_S3_REGION", ""),
            s3_prefix=os.getenv("LC_S3_PREFIX", ""),
            sign_ttl_s=int(os.getenv("LC_SIGN_TTL_S", "3600")),
            cors_origins=_csv("LC_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"),
            frontend_dist=os.getenv("LC_FRONTEND_DIST", ""),
            video_done_ratio=float(os.getenv("LC_VIDEO_DONE_RATIO", "0.9")),
            seed_demo=os.getenv("LC_SEED_DEMO", "1") not in ("0", "false", "no"),
        )
