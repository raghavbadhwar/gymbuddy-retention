"""Class timestamps are stored as naive UTC and displayed in the gym's time zone."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.config import settings


def gym_wall_time(value: datetime) -> datetime:
    return value.replace(tzinfo=ZoneInfo(settings.gym_timezone))


def utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def gym_time(value: datetime | None = None) -> datetime:
    if value is None:
        value = datetime.now(timezone.utc)
    elif value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ZoneInfo(settings.gym_timezone))
