"""Full stop: every city container stops (no CPU, no RAM) until a wake time.

The website files a security task `full_stop`; the security service writes the wake
time to WAKE_FILE, sends a phone push, stops the job and preview containers, then
every compose service, itself last. A systemd user timer of the city user on the
host (ops/wake.py, every 5 minutes) starts the city again once the time has come.
The timer touches HEARTBEAT_FILE at each run, so the website can warn when it is
not installed. Shared by the website, the security service and their tests.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

WAKE_DIR = Path(os.environ.get("CITY_WAKE_DIR", "/srv/city/wake"))
WAKE_FILE = "wake-at"          # one line: the wake time, ISO 8601 UTC
HEARTBEAT_FILE = "timer-ok"    # touched by ops/wake.py at each run
STATE_KEY = "full_stop"        # city_state: {wake_at, at, by} then back_at once the city is up again
MIN_AHEAD = timedelta(minutes=15)
MAX_AHEAD = timedelta(days=90)
HEARTBEAT_MAX_AGE = timedelta(minutes=15)
CONFIRM = "STOP"
CONFIRM_NO_TIMER = "NO-TIMER"
# Compose services stopped in this order (the security service stops itself last):
# first the dispatcher so nothing new starts, the database just before the end.
SERVICE_ORDER = ("dispatcher", "tester", "planner", "web", "ollama", "db")


def parse_wake(value: str) -> datetime:
    """A wake time from the form or the wake file; naive values are UTC."""
    when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def check_wake(when: datetime, now: datetime) -> str | None:
    """None when the wake time is allowed, else why not."""
    if when < now + MIN_AHEAD:
        return "the wake time must be at least 15 minutes ahead"
    if when > now + MAX_AHEAD:
        return "the wake time must be within 90 days"
    return None


def timer_ok(now: datetime, wake_dir: Path | None = None) -> bool:
    """Whether the host wake timer ran in the last 15 minutes."""
    try:
        mtime = (wake_dir or WAKE_DIR).joinpath(HEARTBEAT_FILE).stat().st_mtime
    except OSError:
        return False
    return now - datetime.fromtimestamp(mtime, UTC) <= HEARTBEAT_MAX_AGE


def stop_order(containers: list[dict], service_of, own_service: str = "security") -> list[dict]:
    """The containers to stop, in order: non-compose city containers (jobs, previews,
    scanners, helpers) after the dispatcher, then the services, the database last;
    this service itself is left out (it stops itself at the very end)."""
    def rank(c: dict) -> tuple[int, int]:
        svc = service_of(c)
        if svc == "dispatcher":
            return (0, 0)
        if not svc:
            return (1, 0)
        if svc in SERVICE_ORDER:
            return (2, SERVICE_ORDER.index(svc))
        return (2, len(SERVICE_ORDER) - 1)        # an unknown service: just before the database
    running = [c for c in containers if c.get("State") == "running" and service_of(c) != own_service]
    return sorted(running, key=rank)
