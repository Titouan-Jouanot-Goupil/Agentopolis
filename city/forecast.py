"""When can a waiting job start? The earliest time a worker with its capability can take
it, from the same facts the dispatcher claims with (dispatcher/service.py, claim loop):
enabled, asleep until, audit days, chat jobs, dependencies, the project's state.

Pure: rows in, an answer out. Two kinds of time, never mixed: a reset the provider gave
(the worker is back then) and a next check (it only asks again then: `wake_check`).
`save_for` changes who takes a job, not when: a worker leaves a job aside only while a
weaker one is free to take it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from city import audits

NEVER_STATUS = ("disabled", "removed", "locked", "error")


def _aware(value) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def next_audit(settings: dict, last_date: str | None, after: datetime, now: datetime) -> datetime | None:
    """The first moment from `after` on when audit-day workers may claim: an audit's start,
    or `after` itself on a day whose audit has started (they claim until midnight UTC)."""
    if last_date == after.date().isoformat():
        return after
    if not settings.get("enabled") or not settings.get("days"):
        return None
    hh, mm = (int(x) for x in settings.get("time", "09:00").split(":"))
    for n in range(15):
        day = after.date() + timedelta(days=n)
        if audits.WEEKDAYS[day.weekday()] in settings["days"]:
            return max(after, now, datetime(day.year, day.month, day.day, hh, mm, tzinfo=UTC))
    return None


def free_at(worker: dict, kind: str, now: datetime, audit: dict, audit_last: str | None) -> tuple[datetime, bool] | None:
    """(when this worker can claim, whether that is only a next check), or None for never."""
    config = worker.get("config") or {}
    if config.get("enabled") is not True or worker.get("status") in NEVER_STATUS:
        return None
    at, check = now, False
    if worker["status"] == "sleeping":
        at = max(_aware(worker.get("available_at")) or now, now)
        check = bool(worker.get("wake_check"))
    if config.get("only_during") == "audit" and kind != "chat":
        at = next_audit(audit, audit_last, at, now)
        if at is None:
            return None
    return at, check


def forecast(capability: str, workers: list[dict], now: datetime, audit: dict, audit_last: str | None,
             kind: str = "work") -> dict:
    """{"state": "now" | "busy" | "later" | "check" | "never", "at", "worker", "check"}.

    `at` and `worker` are the first certain start; `check` is an earlier next check
    ({"at", "worker"}) that may bring one sooner, or the only thing known."""
    certain, checks = [], []
    for w in workers:
        if capability not in (w.get("capabilities") or []):
            continue
        found = free_at(w, kind, now, audit, audit_last)
        if found is None:
            continue
        at, check = found
        entry = {"at": at, "worker": w["name"], "slug": w["slug"],
                 "rank": (w.get("config") or {}).get("rank", 50),
                 "busy": at <= now and (w.get("running") or 0) >= (w.get("max_running") or 1)}
        (checks if check else certain).append(entry)
    def order(e: dict) -> tuple:
        return e["at"], e["busy"], e["rank"], e["slug"]

    first = min(certain, key=order, default=None)
    check = min(checks, key=order, default=None)
    if first is None:
        if check is None:
            return {"state": "never", "at": None, "worker": None, "slug": None, "check": None}
        return {"state": "check", "at": None, "worker": None, "slug": None, "check": check}
    state = "later" if first["at"] > now else "busy" if first["busy"] else "now"
    return {"state": state, "at": first["at"], "worker": first["worker"], "slug": first["slug"],
            "check": check if check and check["at"] < first["at"] else None}


async def load(records) -> dict:
    """What every forecast needs, read once."""
    workers = await records.workers_list(include_removed=False)
    return {"workers": workers, "now": datetime.now(UTC),
            "audit": audits.normalize(await records.state_get(audits.STATE_KEY)),
            "audit_last": (await records.state_get(audits.LAST_KEY) or {}).get("date")}


async def for_job(records, job: dict, project: dict | None) -> dict | None:
    """The forecast of one waiting job, with the jobs it still waits for. None when it is not waiting."""
    if job.get("status") not in ("ready", "retry"):
        return None
    facts = await load(records)
    if job.get("kind") == "chat":                     # the admins and the person asking chose who may answer
        refused, skipped = await records.chat_choices((job.get("pre_review") or {}).get("asker") or 0)
        facts["workers"] = [w for w in facts["workers"] if w["slug"] not in refused | skipped]
    out = forecast(job["capability"], kind=job.get("kind") or "work", **facts)
    waits = []
    for dep in job.get("depends_on") or []:
        row = await records.job_get(dep)
        if row is None or row["status"] != "accepted":
            waits.append(dep)
    return {**out, "capability": job["capability"], "waits_for": waits,
            "project_stopped": bool(project and project.get("status") != "active")}


async def for_queue(records, jobs: list[dict]) -> list[dict]:
    """One line per capability that waiting jobs need and no worker can take now."""
    waiting: dict[str, int] = {}
    for j in jobs:
        if j.get("status") in ("ready", "retry") and j.get("kind") != "chat":
            waiting[j["capability"]] = waiting.get(j["capability"], 0) + 1
    if not waiting:
        return []
    facts = await load(records)
    lines = [{**forecast(cap, **facts), "capability": cap, "jobs": n, "waits_for": [], "project_stopped": False}
             for cap, n in sorted(waiting.items())]
    return [line for line in lines if line["state"] not in ("now", "busy")]
