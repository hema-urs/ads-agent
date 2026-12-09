"""Client-local time. Every "today" and "how much of the day has passed" goes through here."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo


def now(tz: str) -> datetime:
    return datetime.now(ZoneInfo(tz))


def today(tz: str) -> date:
    return now(tz).date()


def day_fraction(tz: str, at: datetime | None = None) -> float:
    t = at or now(tz)
    return (t.hour * 3600 + t.minute * 60 + t.second) / 86400
