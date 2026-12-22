"""Times as the website shows them: in `display_timezone`, with the zone's name. Storage,
schedules and settings stay in UTC; only what a page prints goes through here."""

from __future__ import annotations

from contextvars import ContextVar
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

_zone: ContextVar[str] = ContextVar("city_zone", default="UTC")


def local(value: datetime) -> datetime:
    return value.astimezone(ZoneInfo(_zone.get()))


def fmt_dt(value: datetime | str | None) -> str:
    """2026-12-17 10:41 CET. Also takes the ISO text kept in state rows."""
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return local(value).strftime("%Y-%m-%d %H:%M %Z")


def fmt_time(value: datetime) -> str:
    """10:41 CET"""
    return local(value).strftime("%H:%M %Z")


def fmt_near(value: datetime, now: datetime | None = None) -> str:
    """The time alone when it is today, else with its date."""
    return fmt_time(value) if local(value).date() == local(now or datetime.now(UTC)).date() else fmt_dt(value)


def utc_time(text: object, now: datetime | None = None) -> str:
    """A UTC time of day from a setting ("09:00"), with today's local equivalent beside
    it: "09:00 UTC (10:00 CET)"."""
    try:
        hour, minute = (int(x) for x in str(text).split(":")[:2])
        at = datetime.combine((now or datetime.now(UTC)).date(), time(hour, minute), tzinfo=UTC)
    except ValueError:
        return str(text)
    shown = f"{hour:02d}:{minute:02d} UTC"
    return shown if fmt_time(at) == shown else f"{shown} ({fmt_time(at)})"


class LocalTime:
    """ASGI middleware: the zone of this request, from the settings as they are now."""

    def __init__(self, app, zone):
        self.app, self.zone = app, zone

    async def __call__(self, scope, receive, send) -> None:
        token = _zone.set(self.zone())
        try:
            await self.app(scope, receive, send)
        finally:
            _zone.reset(token)
