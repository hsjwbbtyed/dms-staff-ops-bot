"""One place for time zones. Display time is US Eastern (America/New_York, EST/EDT with DST);
the audit trail also records US Pacific and Beijing time of the same instant. UTC is kept as the neutral reference."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")        # primary / display
PT = ZoneInfo("America/Los_Angeles")     # US west coast
BJ = ZoneInfo("Asia/Shanghai")           # Beijing
UTC = timezone.utc
_FMT = "%Y-%m-%d %H:%M:%S"


def now_utc() -> datetime:
    return datetime.now(UTC)


def fmt(dt: datetime, zone=ET, *, abbr: bool = True) -> str:
    """'2026-11-30 14:00:00 EST'. Naive datetimes are taken as UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    local = dt.astimezone(zone)
    return local.strftime(_FMT + (" %Z" if abbr else ""))


def stamps(dt: datetime | None = None) -> dict[str, str]:
    """All four renderings of one instant (what the audit table stores)."""
    dt = dt or now_utc()
    return {"utc": fmt(dt, UTC, abbr=False), "et": fmt(dt, ET), "pt": fmt(dt, PT), "bj": fmt(dt, BJ)}


def utc_text_to_et(ts: str) -> str:
    """Audit rows written before the zone columns existed only have ts = 'YYYY-MM-DD HH:MM:SS' in UTC."""
    return fmt(datetime.strptime(ts, _FMT), ET)
