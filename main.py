import logging

from app.bot import ResetBot
from app.config import Config
from app.dms import DmsClient, LoginTokenProvider, StaticTokenProvider
from app.security import Audit


def _load_dotenv(path: str = ".env") -> None:
    """Minimal .env loader (real environment variables win)."""
    import os
    try:
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    except FileNotFoundError:
        pass


def main() -> None:
    _load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = Config.from_env()
    if not (cfg.lark_app_id and cfg.lark_app_secret):
        raise SystemExit("LARK_APP_ID / LARK_APP_SECRET not set (copy .env.example to .env and load it)")

    tokens = (StaticTokenProvider(cfg.dms_token) if cfg.dms_token
              else LoginTokenProvider(cfg.dms_username, cfg.dms_password))
    dms = DmsClient(cfg.dms_base_url, cfg.dms_auth_tag, tokens, cfg.dms_user_type)
    ResetBot(cfg, dms, Audit(cfg.audit_db_path)).run()


if __name__ == "__main__":
    main()
