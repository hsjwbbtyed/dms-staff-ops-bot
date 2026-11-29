import argparse
import logging
import os

from app.bot import StaffOpsBot
from app.config import Config
from app.core.audit import Audit
from app.core.dms import DmsClient, LoginTokenProvider, StaticTokenProvider


def load_env_file(path: str) -> None:
    """Minimal KEY=VALUE loader (no extra dependency). Real environment variables win."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.split(" #")[0].strip().strip("\"'"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=os.getenv("BOT_ENV_FILE", ".env"),
                    help="env file for this bot (one file per Lark app), default .env")
    env_file = ap.parse_args().env
    if os.path.exists(env_file):
        load_env_file(env_file)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = Config.from_env()
    if not (cfg.lark_app_id and cfg.lark_app_secret):
        raise SystemExit("LARK_APP_ID / LARK_APP_SECRET not set (copy .env.example to .env and load it)")
    tokens = (StaticTokenProvider(cfg.dms_token) if cfg.dms_token
              else LoginTokenProvider(cfg.dms_username, cfg.dms_password))
    dms = DmsClient(cfg.dms_base_url, cfg.dms_auth_tag, tokens, rate_limit_wait_s=cfg.dms_rate_limit_wait_s)
    logging.info("starting: status(enabled=%s dry_run=%s) reset(enabled=%s dry_run=%s internal=%s) provision(enabled=%s dry_run=%s)",
                 cfg.status.enabled, cfg.status.dry_run, cfg.reset.enabled, cfg.reset.dry_run,
                 cfg.internal_enabled, cfg.provision.enabled, cfg.provision.dry_run)
    StaffOpsBot(cfg, dms, Audit(cfg.audit_db_path)).run()


if __name__ == "__main__":
    main()
