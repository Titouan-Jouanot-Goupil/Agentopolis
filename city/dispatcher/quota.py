"""When a worker that hit its quota may work again.

In this order (PLAN.md, Quotas, sleep and wake-up):
1. The reset time in the error itself (the adapter reads it from the CLI's
   message: Codex says "Try again at 3:12 PM"), source "error". Further than 8 days away: checked after 8 days, source "far".
2. A fixed daily reset from the worker file, `[limits] reset = "daily"` with
   `reset_time = "HH:MM"` in UTC (00:00 by default), source "daily".
3. A calendar-month quota, `[limits] reset = "monthly"`: 00:00 UTC on the 1st,
   checked with a test request at least every 8 days (the provider may count its
   month differently), source "monthly".
4. Otherwise back off 15, 30, 60, then 120 minutes, source "backoff". The
   worker then sends one tiny test request before it takes a job again, so a
   quota that has not reset yet costs no job a handoff.

A quota is a reason to sleep, never to switch to a paid path.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

BACKOFF_MINUTES = (15, 30, 60, 120)
MIN_SLEEP = timedelta(minutes=1)
MAX_SLEEP = timedelta(days=8)          # Codex has weekly limits: "try again in 4 days 2 hours"
SOURCES = {"error": "the reset time in the error", "daily": "the daily reset in its file",
           "monthly": "a check with a test request; the monthly quota should reset on the 1st, 00:00 UTC",
           "far": "a check with a test request; the error gives a reset further away",
           "backoff": "not a reset time, only the next check: the provider gives none"}
CHECK_FIRST = ("monthly", "far", "backoff")   # the reset time is not certain: a test request before any job
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_utc(value) -> datetime | None:
    """An ISO time from a report (untrusted): aware, UTC, or None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC)


def next_daily(reset_time: str, now: datetime) -> datetime:
    m = _HHMM.match(reset_time or "00:00") or _HHMM.match("00:00")
    at = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


def backoff(quota_hits: int) -> timedelta:
    """quota_hits: the quota errors in a row before this one."""
    return timedelta(minutes=BACKOFF_MINUTES[min(max(quota_hits, 0), len(BACKOFF_MINUTES) - 1)])


def wake_time(report: dict, limits: dict, quota_hits: int, now: datetime) -> tuple[datetime, str]:
    """(when the worker may work again, how that was decided: error | far | daily | monthly | backoff)."""
    reset = parse_utc(report.get("resets_at"))
    if reset is not None and reset > now:
        if reset > now + MAX_SLEEP:
            return now + MAX_SLEEP, "far"
        return max(reset, now + MIN_SLEEP), "error"
    if (limits or {}).get("reset") == "daily":
        return next_daily(str(limits.get("reset_time") or "00:00"), now), "daily"
    if (limits or {}).get("reset") == "monthly" and now.day > 1:
        first = (now.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return min(first, now + MAX_SLEEP), "monthly"
    return now + backoff(quota_hits), "backoff"
