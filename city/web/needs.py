"""Admin-only problems shared by the Security and City pages."""

from __future__ import annotations

import re
from city.web.i18n import tr


LOGIN_RE = re.compile(r"not signed in|login|sign(ed)? out|expired|oauth|authentication", re.I)
LIMIT_RE = re.compile(r"not signed in|log ?in|oauth|authentication|pro limit|quota|rate limit|usage limit|"
                      r"limit reached|limit exceeded", re.I)


def _text(value) -> str:
    return str(value or "").strip()


async def needs_you(records) -> list[dict]:
    items: list[dict] = []
    workers = await records.workers_list(include_removed=False)
    ready = await records.job_list(status="ready", limit=1000)
    ready += await records.job_list(status="retry", limit=1000)
    failed_jobs = await records.job_list(status="failed", limit=1000)

    for worker in workers:
        worker_jobs = [job for job in failed_jobs if job.get("worker_id") == worker.get("id")]
        job_errors = []
        for job in worker_jobs:
            report = job.get("report") if isinstance(job.get("report"), dict) else {}
            job_errors.extend((job.get("last_error"), report.get("error"), job.get("log_tail")))
        blob = " ".join(_text(v) for v in (
            worker.get("last_error"), worker.get("test_error"), worker.get("login_status"),
            (worker.get("test_result") or {}).get("error") if isinstance(worker.get("test_result"), dict) else "",
            *job_errors,
        ))
        if LOGIN_RE.search(blob):
            items.append({
                "key": f"worker-login:{worker['slug']}",
                "text": tr("Log in to {name} again on the Workers page, then test its login.", name=worker['name']),
            })

    enabled = [w for w in workers
               if (w.get("config") or {}).get("enabled", True)
               and w["status"] not in ("removed", "locked", "disabled")
               and w.get("adapter") != "drill"]
    if ready and enabled and all(w["status"] in ("sleeping", "error") for w in enabled):
        until = []
        for worker in enabled:
            if worker["status"] != "sleeping":
                continue
            value = worker.get("resets_at") or worker.get("available_at")
            if value:
                until.append(str(value))
        has_errors = any(w["status"] == "error" for w in enabled)
        if has_errors:
            action = tr("Fix the worker errors")
            when = tr("; sleeping workers wake by {until}", until=max(until)) if until else ""
        else:
            action = tr("Wait until {until}", until=max(until)) if until else tr("Wait for the sleeping workers to wake")
            when = ""
        items.append({
            "key": "all-workers-unavailable",
            "text": tr("{action}; ready jobs are waiting{when}.", action=action, when=when),
        })

    reviews = await records.reviews_recent(3) if hasattr(records, "reviews_recent") else []
    if len(reviews) >= 3:
        first_three = reviews[:3]
        if all(r["status"] in ("failed", "limit") for r in first_three):
            blob = " ".join(_text(r.get("error")) for r in first_three)
            if any(r["status"] == "limit" for r in first_three) or LIMIT_RE.search(blob):
                items.append({
                    "key": "planner-reviews-failed",
                    "text": tr("Sign in to Claude on the Planner page or wait for the Pro limit to reset."),
                })

    patch_runs = await records.patch_runs(2) if hasattr(records, "patch_runs") else []
    if len(patch_runs) >= 2 and all(r["result"] == "failed" for r in patch_runs[:2]):
        items.append({
            "key": "patch-failed-twice",
            "text": tr("Open the failed patch run on the Security page, fix it, and retry Patch now."),
        })

    disk_low = (await records.state_get("patch_disk_low")) if hasattr(records, "state_get") else None
    if disk_low and isinstance(disk_low, dict):
        free = disk_low.get("free_gb", "?")
        min_gb = disk_low.get("min_gb", 10)
        items.append({
            "key": "patch-disk-low",
            "text": (tr("The last patch run was refused: only {free} GB free on the disk (minimum {min_gb} GB). Free disk space (see Docker images and build cache) and retry Patch now on the Security page, or lower patch_min_free_gb in settings.", free=free, min_gb=min_gb)),
        })

    await notify_needs_you(items)
    return items


async def notify_needs_you(items: list[dict]) -> None:
    """Single integration point for one notification per newly active item."""
    if not items:
        return
    # TODO(#147): send newly active item keys through Web Push, and persist the sent keys.
    return
