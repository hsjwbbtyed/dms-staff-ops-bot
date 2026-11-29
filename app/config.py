"""Configuration, loaded from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _csv(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


@dataclass(frozen=True)
class Config:
    # Lark / Feishu app
    lark_app_id: str = ""
    lark_app_secret: str = ""
    lark_domain: str = "lark"       # "lark" = open.larksuite.com, "feishu" = open.feishu.cn

    # DMS
    dms_base_url: str = "https://dms.gofoexpress.com/prod-api"
    dms_auth_tag: str = ""          # static `auth-tag-x` header seen in every request
    dms_token: str = ""             # dev only: bearer token copied from a browser session
    dms_username: str = ""          # service account (used once login is implemented)
    dms_password: str = ""
    dms_user_type: str = "01"       # "01" = external staff, hard-coded on purpose

    # Access control
    allowed_chat_ids: list[str] = field(default_factory=list)
    allowed_open_ids: list[str] = field(default_factory=list)   # empty = anyone in allowed chats
    allowed_email_domains: list[str] = field(default_factory=list)

    # Rate limit per requester
    rate_limit_count: int = 5
    rate_limit_window_s: int = 3600

    audit_db_path: str = "audit.db"

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            lark_app_id=os.getenv("LARK_APP_ID", ""),
            lark_app_secret=os.getenv("LARK_APP_SECRET", ""),
            lark_domain=os.getenv("LARK_DOMAIN", "lark").strip().rstrip("/"),
            dms_base_url=os.getenv("DMS_BASE_URL", cls.dms_base_url).rstrip("/"),
            dms_auth_tag=os.getenv("DMS_AUTH_TAG", ""),
            dms_token=os.getenv("DMS_TOKEN", ""),
            dms_username=os.getenv("DMS_USERNAME", ""),
            dms_password=os.getenv("DMS_PASSWORD", ""),
            allowed_chat_ids=_csv("ALLOWED_CHAT_IDS"),
            allowed_open_ids=_csv("ALLOWED_OPEN_IDS"),
            allowed_email_domains=[d.lower() for d in _csv("ALLOWED_EMAIL_DOMAINS")],
            rate_limit_count=int(os.getenv("RATE_LIMIT_COUNT", "5")),
            rate_limit_window_s=int(os.getenv("RATE_LIMIT_WINDOW_S", "3600")),
            audit_db_path=os.getenv("AUDIT_DB_PATH", "audit.db"),
        )
