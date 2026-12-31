"""Audit days: on weekdays the admin picks, the city starts a headless planner run that
audits the city (and optionally the other projects) and files jobs. Shared by the web
(the form on the Planner page), the dispatcher (when to start) and the planner (the prompt).

The settings live in the database (city_state, key "audit_settings"); the last audit's
UTC date in "audit_last", with when to try again if that run did not get to work.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

STATE_KEY = "audit_settings"
LAST_KEY = "audit_last"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
AREAS = {
    "bugs": "Bugs and tests: run the full suite, read recent failed or retried jobs, patch-run and tester logs; find"
            " crashes, flaky or missing tests.",
    "docs": "Docs: README.md, README-LARGE.md, CONTRIBUTING.md and the help texts against the code: missing or"
            " outdated documentation.",
    "design": "Design and ergonomics: CSS, phone layout (360 px), page organisation, navigation and wording, following"
              " docs/design/STYLE.md.",
    "security": "Security and disk/perf: dependencies, settings, secrets hygiene, disk growth, slow pages and queries.",
}
AREA_LABELS = {"bugs": "Bugs and tests", "docs": "Docs", "design": "Design and ergonomics",
               "security": "Security and disk/perf"}
DEFAULTS = {"enabled": False, "days": [], "time": "09:00", "areas": list(AREAS), "projects": True, "floor": 5,
            "minutes": 90}
MAX_TRIES = 3                 # runs of one audit day that stopped before their work
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def normalize(raw: dict | None) -> dict:
    """Stored or submitted values made safe: unknown keys dropped, bad values replaced by defaults."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    out["enabled"] = raw.get("enabled") is True
    out["days"] = [d for d in WEEKDAYS if d in (raw.get("days") or [])]
    if isinstance(raw.get("time"), str) and TIME_RE.match(raw["time"]):
        out["time"] = raw["time"]
    areas = [a for a in AREAS if a in (raw.get("areas") or [])]
    out["areas"] = areas if areas or "areas" in raw else list(AREAS)
    out["projects"] = raw.get("projects", True) is True
    for key, low, high in (("floor", 0, 50), ("minutes", 20, 240)):
        try:
            value = int(raw.get(key, DEFAULTS[key]))
        except (TypeError, ValueError):
            value = DEFAULTS[key]
        out[key] = min(high, max(low, value))
    return out


def from_form(form) -> tuple[dict, list[str]]:
    """The Planner page's form (a Starlette FormData) as settings, with the errors to show."""
    errors = []
    time_value = str(form.get("time", "")).strip()
    if not TIME_RE.match(time_value):
        errors.append("Time must be HH:MM (UTC), for example 09:00.")
    try:
        floor = int(str(form.get("floor", "")))
        if not 0 <= floor <= 50:
            raise ValueError
    except ValueError:
        errors.append("The budget floor must be a whole number from 0 to 50 (% left).")
        floor = DEFAULTS["floor"]
    try:
        minutes = int(str(form.get("minutes", "")))
        if not 20 <= minutes <= 240:
            raise ValueError
    except ValueError:
        errors.append("The run's time limit must be from 20 to 240 minutes.")
        minutes = DEFAULTS["minutes"]
    days = [d for d in form.getlist("days") if d in WEEKDAYS]
    areas = [a for a in form.getlist("areas") if a in AREAS]
    enabled = form.get("enabled") == "on"
    if enabled and not days:
        errors.append("Pick at least one day, or turn audits off.")
    if enabled and not areas:
        errors.append("Pick at least one area to audit.")
    settings = normalize({"enabled": enabled, "days": days, "time": time_value, "areas": areas,
                          "projects": form.get("projects") == "on", "floor": floor, "minutes": minutes})
    return settings, errors


def try_again(settings: dict, state: dict | None, now: datetime) -> bool:
    """True when today's audit stopped before its work (a usage limit, a failed start) and may start again."""
    state = state or {}
    if not settings.get("enabled") or state.get("date") != now.date().isoformat() or not state.get("again_at"):
        return False
    return datetime.fromisoformat(state["again_at"]) <= now


def after_run(state: dict | None, status: str, sleep_until: datetime | None, now: datetime) -> dict:
    """What "audit_last" becomes when an audit run ends: a limit or a failure is tried again the
    same day, at most MAX_TRIES runs; "busy" (the admin came back) does not count as one."""
    state = {k: v for k, v in (state or {}).items() if k != "again_at"}
    tries = int(state.get("tries") or 1)
    if status == "busy":
        return {**state, "tries": tries - 1, "again_at": now.isoformat()}
    if status in ("limit", "failed") and tries < MAX_TRIES:
        again = max(sleep_until or now, now + timedelta(minutes=30))
        return {**state, "again_at": again.isoformat()}
    return state


def due(settings: dict, now: datetime, last_date: str | None) -> bool:
    """True when today (UTC) is an audit day, its time has come and no audit ran today."""
    if not settings.get("enabled") or not settings.get("days"):
        return False
    if WEEKDAYS[now.weekday()] not in settings["days"]:
        return False
    if last_date == now.date().isoformat():
        return False
    hh, mm = (int(x) for x in settings.get("time", "09:00").split(":"))
    return (now.hour, now.minute) >= (hh, mm)
