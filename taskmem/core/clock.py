"""Time helpers shared by every op. Timestamps in notes are UTC ISO-8601 with `Z`; dates
(`YYYY-MM-DD`) and log times are local. Ops take an optional `now` so tests can pin the clock."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def utc_now(now: datetime | None = None) -> datetime:
    """`now` (or the current time) as an aware UTC datetime."""
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return iso_z(utc_now())


def local_today(now: datetime | None = None) -> str:
    return utc_now(now).astimezone().strftime("%Y-%m-%d")


def local_days_ago(now: datetime, days: int) -> str:
    """The local date `days` before `now`, as YYYY-MM-DD (for "older than N days" checks)."""
    return (now.astimezone() - timedelta(days=days)).strftime("%Y-%m-%d")


def parse_dt(value) -> datetime | None:
    """An ISO-8601 string as an aware datetime (naive → UTC); None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
