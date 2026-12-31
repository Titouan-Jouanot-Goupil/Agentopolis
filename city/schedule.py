"""What the city will do by itself: the Schedule page lists every planned event of the
next days, computed from the settings and the database (no guess about jobs that may
or may not reach review: those are described as recurring conditions instead)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

from city import audits
from city.web.i18n import tr

WEEKDAYS = audits.WEEKDAYS


def _at(day: date, hhmm: str) -> datetime:
    hh, mm = (int(x) for x in str(hhmm).split(":")[:2])
    return datetime.combine(day, time(hh, mm), tzinfo=UTC)


def _when(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def events(settings, now: datetime, *, projects: list[dict], workers: list[dict], audit: dict,
           self_deploy: dict, self_publish: dict, audit_last: str | None = None, days: int = 7) -> list[dict]:
    """Every planned event from now to the end of the last day (UTC), sorted by time.
    Each event: {"at": datetime, "kind": str, "title": str, "detail": str}."""
    end = datetime.combine(now.date() + timedelta(days=days), time(0), tzinfo=UTC)
    out: list[dict] = []

    def add(at: datetime | None, kind: str, title: str, detail: str = "") -> None:
        if at is not None and now <= at < end:
            out.append({"at": at, "kind": kind, "title": title, "detail": detail})

    auto_patch = getattr(settings, "security_auto_patch", False)
    self_project = getattr(settings, "city_self_project", "")
    weekly_day = getattr(settings, "tester_weekly_day", "sun")
    for n in range(days + 1):
        day = now.date() + timedelta(days=n)
        nightly = [tr("security scan"), tr("database backup"), tr("release check")]
        if self_project:
            nightly.append(tr("self-deploy of {project}'s main", project=self_project))
        if auto_patch:
            nightly.append(tr("image patch run"))
        add(_at(day, settings.security_nightly_utc), "security", tr("Nightly security run"), ", ".join(nightly))
        add(_at(day, settings.tester_passive_utc), "tester", tr("Passive website scan (ZAP baseline)"))
        if WEEKDAYS[day.weekday()] == weekly_day:
            add(_at(day, settings.tester_attack_utc), "tester", tr("Weekly attack scan"))
            if getattr(settings, "tester_drills", True):
                add(_at(day, settings.tester_drills_utc), "tester", tr("Weekly crash drills"))
            add(_at(day, settings.tester_restore_utc), "tester", tr("Weekly backup restore test"))
            add(_at(day, settings.tester_review_utc), "tester", tr("Weekly code review"))
            add(_at(day, settings.tester_review_utc), "tester", tr("Weekly layout check"), tr("every page at phone, tablet and desktop sizes"))
        for p in projects:
            if p.get("ideas_enabled") and p.get("status") == "active":
                per_day = int(p.get("ideas_per_day") or 1)
                topics = p.get("ideas_topics") or []
                add(_at(day, p.get("ideas_time") or "09:00"), "ideas",
                    tr("Daily ideas for {project}", project=p["name"]),
                    tr("ideas: {n}", n=per_day) + (tr(", topics: {n}", n=len(topics)) if topics else ""))
        if audit.get("enabled") and WEEKDAYS[day.weekday()] in audit.get("days", []) and \
                audit_last != day.isoformat():
            areas = ", ".join(tr(audits.AREA_LABELS[a]) for a in audit.get("areas", []))
            add(_at(day, audit.get("time", "09:00")), "planner", tr("Audit day: planner audit run"),
                areas + tr("; up to {n} min", n=audit.get("minutes", 90)) + (tr("; then the other projects") if audit.get("projects") else ""))

    for w in workers:
        if w.get("status") in ("sleeping",) and (at := _when(w.get("available_at"))):
            add(at, "worker", tr("{worker} wakes up", worker=w.get("name") or w.get("slug")), tr("its quota resets; it takes waiting jobs"))

    deployed, at = self_deploy.get("deployed"), _when(self_deploy.get("at"))
    if self_project and deployed and at and deployed != self_publish.get("commit") and self_deploy.get("result") in ("ok", "nothing"):
        hours = int(getattr(settings, "city_publish_after_hours", 24))
        add(max(at + timedelta(hours=hours), now), "security", tr("Self-publish to GitHub"),
            tr("{commit} after {n} h without a failed patch run", commit=deployed[:10], n=hours))
    out.sort(key=lambda e: e["at"])
    return out


def recurring(settings) -> list[str]:
    """What runs on conditions rather than at a time."""
    lines = [tr("Health check every {minutes} min; website checks every {hours} h.",
                minutes=settings.tester_health_minutes, hours=settings.tester_website_hours)]
    if getattr(settings, "planner_auto_review", False):
        lines.append(tr("Automatic reviews when jobs reach review: at most one every {minutes} min, {n} a day, once your planner session has been quiet {idle} min.",
                        minutes=settings.planner_review_minutes, n=settings.planner_reviews_per_day,
                        idle=settings.planner_idle_minutes))
    if getattr(settings, "issues_repo", ""):
        lines.append(tr("GitHub issues of {repo} checked every {minutes} min; new or edited ones start an issue run.",
                        repo=settings.issues_repo, minutes=settings.issues_check_minutes))
    lines.append(tr("Workers take ready jobs as soon as they are free; the watchdog restarts an unhealthy service and cleans the disk at 85%."))
    return lines
