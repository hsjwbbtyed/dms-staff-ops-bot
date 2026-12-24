"""Configuration from environment variables (see .env.example)."""
from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass, field


def _csv(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class FeatureCfg:
    """Per-feature switches: each feature is enabled, dry-run and whitelisted on its own."""
    enabled: bool = True
    dry_run: bool = True                       # safe by default
    allowed_chat_ids: list[str] = field(default_factory=list)
    allowed_open_ids: list[str] = field(default_factory=list)   # empty = anyone in allowed chats

    @classmethod
    def from_env(cls, prefix: str) -> "FeatureCfg":
        return cls(enabled=_bool(f"{prefix}_ENABLED", True), dry_run=_bool(f"{prefix}_DRY_RUN", True),
                   allowed_chat_ids=_csv(f"{prefix}_ALLOWED_CHAT_IDS"),
                   allowed_open_ids=_csv(f"{prefix}_ALLOWED_OPEN_IDS"))


@dataclass(frozen=True)
class Config:
    lark_app_id: str = ""
    lark_app_secret: str = ""
    lark_domain: str = "lark"
    dms_base_url: str = "https://dms.gofoexpress.com/prod-api"
    dms_auth_tag: str = "unauthorized"
    dms_token: str = ""
    dms_username: str = ""
    token_plugin_config: str = ""     # login file of the dms-token-plugin; when set it provides the DMS token
    token_plugin_target: str = ""
    dms_login_url: str = "https://dms.gofoexpress.com/login"
    dms_password: str = ""
    dms_keepalive_s: int = 600
    dms_rate_limit_wait_s: float = 30
    owner_open_id: str = ""
    done_emoji: str = "DONE"
    lark_email_domain: str = "gofo.com"   # company mailbox domain: "Yuna Liu" is looked up as yuna.liu@<this> (Lark user lookup by email)
    ack_emoji: str = "Get"           # 收到: put on a message when the bot only opened a form / card; DONE only after something was written
    rate_limit_count: int = 30
    rate_limit_window_s: int = 3600
    audit_db_path: str = "audit.db"
    auto_open_groups: bool = False  # True: every group the bot is in is open to anyone for the open_features
    open_features: list[str] = field(default_factory=lambda: ["query"])   # what others may use there
    auto_detect_features: list[str] = field(default_factory=list)   # no @ needed for these ("swap" 换车队, "query" 查询, "fleet" 加/减岗位) ...
    auto_detect_chat_ids: list[str] = field(default_factory=list)   # ... but only in these groups, and only from BOT_ALLOWED_OPEN_IDS
    alert_window_s: int = 600    # the same kind of fault is DM'd to the owner once per this many seconds, the rest merged
    heartbeat_hour: int = 9      # a daily "I am alive" DM to the owner at this hour, US Eastern (0-23); -1 = off
    alert_digest_s: int = 3600   # one digest of the no-result replies (not found / not understood / refused) per this many seconds; 0 = off
    query_mask_open_users: bool = False  # True: 查询 shows name/phone masked unless the asker is an admin or in the IT group (default off: cards show real data)
    reset_it_chat_ids: list[str] = field(default_factory=list)   # members of these groups may use 重置密码 (nothing else)
    reset_it_open_ids: list[str] = field(default_factory=list)   # or these people, listed one by one
    grant_admin_chat_ids: list[str] = field(default_factory=list)   # members of these groups may add / remove menu permissions (DM only)
    # people named by their Lark employee number (e.g. GL502212) who may use 重置密码 and NOTHING else, DM or group
    reset_allowed_employee_nos: list[str] = field(default_factory=list)
    trusted_any_chat: bool = False  # True: people in BOT_ALLOWED_OPEN_IDS skip the per-feature chat whitelists
    open_to_all: bool = False       # False (fail-closed): only BOT_ALLOWED_OPEN_IDS, or OWNER_OPEN_ID when that list is empty
    card_ttl_s: int = 600           # a confirm card older than this cannot be clicked (restarts forget what was clicked)
    max_event_age_s: int = 120      # older events (Lark redelivers a backlog after a reconnect) are dropped
    status: FeatureCfg = field(default_factory=FeatureCfg)
    reset: FeatureCfg = field(default_factory=FeatureCfg)
    grant: FeatureCfg = field(default_factory=FeatureCfg)
    fleet: FeatureCfg = field(default_factory=FeatureCfg)
    query: FeatureCfg = field(default_factory=FeatureCfg)
    change_phone: FeatureCfg = field(default_factory=FeatureCfg)
    create: FeatureCfg = field(default_factory=lambda: FeatureCfg(enabled=False))   # 创建账号: off until CREATE_ENABLED=true
    reset_email_domains: list[str] = field(default_factory=list)
    # extra domains accepted for the mailbox TYPED in a reset command (external staff have no company mailbox)
    reset_target_email_domains: list[str] = field(default_factory=lambda: ["gmail.com", "outlook.com"])
    # open_id -> work mailbox, maintained by admins (RESET_EMAIL_MAP=ou_x=a@gofo.com,ou_y=b@gofo.com).
    # When non-empty it is the ONLY source of the requester's mailbox: unlisted people are refused.
    reset_email_map: dict[str, str] = field(default_factory=dict)
    # Bot-wide: when non-empty ONLY these Lark open_ids may use any feature (e.g. the IT team).
    bot_allowed_open_ids: list[str] = field(default_factory=list)
    internal_enabled: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            lark_app_id=os.getenv("LARK_APP_ID", ""),
            lark_app_secret=os.getenv("LARK_APP_SECRET", ""),
            lark_domain=os.getenv("LARK_DOMAIN", "lark").lower(),
            dms_base_url=os.getenv("DMS_BASE_URL", cls.dms_base_url).rstrip("/"),
            dms_auth_tag=os.getenv("DMS_AUTH_TAG", cls.dms_auth_tag),
            dms_token=os.getenv("DMS_TOKEN", ""),
            dms_username=os.getenv("DMS_USERNAME", ""),
            token_plugin_config=os.getenv("DMS_TOKEN_PLUGIN_CONFIG", ""),
            token_plugin_target=os.getenv("DMS_TOKEN_PLUGIN_TARGET", ""),
            dms_login_url=os.getenv("DMS_LOGIN_URL", cls.dms_login_url),
            dms_password=os.getenv("DMS_PASSWORD", ""),
            dms_keepalive_s=int(os.getenv("DMS_KEEPALIVE_S", "600")),
            dms_rate_limit_wait_s=float(os.getenv("DMS_RATE_LIMIT_WAIT_S", "30")),
            owner_open_id=os.getenv("OWNER_OPEN_ID", ""),
            done_emoji=os.getenv("DONE_EMOJI", "DONE"),
            lark_email_domain=os.getenv("LARK_EMAIL_DOMAIN", "gofo.com").strip().lstrip("@").lower() or "gofo.com",
            ack_emoji=os.getenv("ACK_EMOJI", "Get"),
            rate_limit_count=int(os.getenv("RATE_LIMIT_COUNT", "30")),
            rate_limit_window_s=int(os.getenv("RATE_LIMIT_WINDOW_S", "3600")),
            audit_db_path=os.getenv("AUDIT_DB_PATH", "audit.db"),
            max_event_age_s=int(os.getenv("MAX_EVENT_AGE_S", "120")),
            open_to_all=_bool("BOT_OPEN_TO_ALL", False),
            trusted_any_chat=_bool("TRUSTED_ANY_CHAT", False),
            reset_it_chat_ids=_csv("RESET_IT_CHAT_IDS"),
            reset_it_open_ids=_csv("RESET_IT_OPEN_IDS"),
            grant_admin_chat_ids=_csv("GRANT_ADMIN_CHAT_IDS"),
            reset_allowed_employee_nos=[n.upper() for n in _csv("RESET_ALLOWED_EMPLOYEE_NOS")],
            auto_open_groups=_bool("AUTO_WHITELIST_GROUPS", False),
            open_features=[f.lower() for f in _csv("BOT_OPEN_FEATURES")] or ["query"],
            auto_detect_features=[f.lower() for f in _csv("AUTO_DETECT_FEATURES")],
            auto_detect_chat_ids=_csv("AUTO_DETECT_CHAT_IDS"),
            query_mask_open_users=_bool("QUERY_MASK_OPEN_USERS", False),
            alert_window_s=int(os.getenv("ALERT_WINDOW_S", "600")),
            alert_digest_s=int(os.getenv("ALERT_DIGEST_S", "3600")),
            heartbeat_hour=int(os.getenv("HEARTBEAT_HOUR", "9")),
            card_ttl_s=int(os.getenv("CARD_TTL_S", "600")),
            status=FeatureCfg.from_env("STATUS"),
            reset=FeatureCfg.from_env("RESET"),
            grant=FeatureCfg.from_env("GRANT"),
            fleet=FeatureCfg.from_env("FLEET"),
            query=FeatureCfg.from_env("QUERY"),
            change_phone=FeatureCfg.from_env("CHANGE_PHONE"),
            create=dataclasses.replace(FeatureCfg.from_env("CREATE"), enabled=_bool("CREATE_ENABLED", False)),
            reset_email_domains=[d.lower() for d in _csv("RESET_EMAIL_DOMAINS")],
            reset_target_email_domains=([d.lower() for d in _csv("RESET_TARGET_EMAIL_DOMAINS")]
                                        if os.getenv("RESET_TARGET_EMAIL_DOMAINS") is not None
                                        else ["gmail.com", "outlook.com"]),
            bot_allowed_open_ids=[i.lower() for i in _csv("BOT_ALLOWED_OPEN_IDS")],
            reset_email_map={k.strip().lower(): v.strip().lower() for k, _, v in
                             (x.partition("=") for x in _csv("RESET_EMAIL_MAP")) if k.strip() and v.strip()},
            internal_enabled=_bool("INTERNAL_ENABLED", False),
        )
