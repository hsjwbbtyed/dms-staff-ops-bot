import logging
import os
from pathlib import Path
from datetime import datetime

from app.bot import StaffOpsBot
from app.config import Config
from app.core.audit import Audit
from app.core.dms import DmsClient, LoginTokenProvider, PluginTokenProvider, StaticTokenProvider
from app.timeutil import ET, UTC, fmt


class EasternFormatter(logging.Formatter):
    """Log lines carry US Eastern time with the zone abbreviation (EST/EDT), not the container's UTC clock."""

    def formatTime(self, record, datefmt=None):
        return fmt(datetime.fromtimestamp(record.created, UTC), ET)


def _load_dotenv(path: str = ".env") -> None:
    """Minimal .env loader (real environment variables win)."""
    import os
    import re
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = re.sub(r"\s+#.*$", "", v).strip()          # trailing "  # comment"
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":   # optional surrounding quotes
                    v = v[1:-1]
                os.environ.setdefault(k.strip(), v)
    except FileNotFoundError:
        pass


def main() -> None:
    _load_dotenv()
    fmt = EasternFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    log_file = os.getenv("LOG_FILE", "").strip()          # optional: also write a rotating file you can read without sudo
    if log_file:
        from logging.handlers import RotatingFileHandler
        old = os.umask(0o077)                              # the log holds message ids and Lark connection tickets: owner only
        try:
            handlers.append(RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8"))
        finally:
            os.umask(old)
    for h in handlers:
        h.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=handlers)
    cfg = Config.from_env()
    if not (cfg.lark_app_id and cfg.lark_app_secret):
        raise SystemExit("LARK_APP_ID / LARK_APP_SECRET not set (copy .env.example to .env and load it)")
    login = (LoginTokenProvider(cfg.dms_username, cfg.dms_password, cfg.dms_login_url)
             if cfg.dms_username and cfg.dms_password else None)
    # a static DMS_TOKEN is used first; when it expires (and credentials exist) log in automatically
    tokens = StaticTokenProvider(cfg.dms_token, fallback=login) if cfg.dms_token else (
        login or LoginTokenProvider("", ""))
    if cfg.token_plugin_config:                      # the token plugin keeps the token alive (preferred)
        target = cfg.token_plugin_target or str(Path(cfg.token_plugin_config).with_name("bot-token.env"))
        tokens = PluginTokenProvider(cfg.token_plugin_config, target)
    dms = DmsClient(cfg.dms_base_url, cfg.dms_auth_tag, tokens, rate_limit_wait_s=cfg.dms_rate_limit_wait_s)
    try:                                              # which code is this? (a pull without a restart is easy to miss)
        import subprocess
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(Path(__file__).parent), capture_output=True,
                                text=True, timeout=5).stdout.strip() or "?"
    except Exception:  # noqa: BLE001
        commit = "?"
    logging.info("version: commit=%s dir=%s", commit, Path(__file__).resolve().parent)
    logging.info("starting: status(enabled=%s dry_run=%s) reset(enabled=%s dry_run=%s internal=%s) "
                 "grant(enabled=%s dry_run=%s) fleet(enabled=%s dry_run=%s) query(enabled=%s)",
                 cfg.status.enabled, cfg.status.dry_run, cfg.reset.enabled, cfg.reset.dry_run,
                 cfg.internal_enabled, cfg.grant.enabled, cfg.grant.dry_run, cfg.fleet.enabled, cfg.fleet.dry_run, cfg.query.enabled)
    bot = StaffOpsBot(cfg, dms, Audit(cfg.audit_db_path))
    bot.version = commit
    from app.core.security import restrict_file_mode
    fixed = restrict_file_mode(cfg.audit_db_path)             # audit.db holds raw employee/task data: owner only
    if fixed:
        logging.info("restricted file mode (600) on %d database file(s)", len(fixed))
    from app.sage_bridge import start_from_env      # Sage 入口（@Sage 发指令，以 Sage 身份回）：SAGE_BRIDGE_PORT 不设 = 关
    try:
        start_from_env(bot)
    except Exception:  # noqa: BLE001 - the Sage entry must never keep the bot itself from starting
        logging.exception("sage bridge failed to start")
    bot.run()


if __name__ == "__main__":
    main()
