"""Environment helpers shared by DMS services."""
import os


def csv_env(name: str, default: str = "") -> list[str]:
    """Keep order and case. Explicitly empty settings override the default."""
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]
