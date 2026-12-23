"""Admin-only problems shared by the Security and City pages."""

from __future__ import annotations

import re
from city.web.i18n import tr
from city.workers.login_steps import looks_signed_out


LIMIT_RE = re.compile(r"not signed in|log ?in|oauth|authentication|pro limit|quota|rate limit|usage limit|"
                      r"limit reached|limit exceeded", re.I)


def _text(value) -> str:
    return str(value or "").strip()


CREDENTIAL_CHECKS_KEY = "credential_checks"     # written by the dispatcher (maybe_check_credentials)


def repair_steps(kind: str | None) -> str:
    if kind == "ssh":
        return tr("To repair a deploy key: in the repository's settings on the provider, open Deploy keys, "
                  "make sure this key is there and tick Allow write access (add it again if it was removed), "
                  "then choose the credential again on the project's page to check it now.")
    return tr("To repair a token: create a new token for the remote that can push (on GitHub, Contents write "
              "access, and Pull requests write access to open pull requests) and save it in Settings, "
              "Git credentials; then choose it again on the project's page to check it now.")


async def credential_refusals(records, projects: list[dict] | None = None) -> dict[int, dict]:
    """Project id -> the last check, for each project whose credential the remote refused.
    A check of another credential or URL than the project's current ones does not count;
    a passing check, or a network error, leaves nothing here."""
    if not hasattr(records, "state_get") or not hasattr(records, "project_list"):
        return {}
    checks = await records.state_get(CREDENTIAL_CHECKS_KEY) or {}
    out = {}
    for project in projects if projects is not None else await records.project_list(include_archived=False):
        last = checks.get(str(project["id"]))
        if (isinstance(last, dict) and last.get("verdict") == "refused"
                and last.get("credential") == project.get("credential")
                and last.get("url") == project.get("repo_url")
                and project.get("allow_pull_requests") and project.get("status") == "active"):
            out[project["id"]] = last
    return out


async def needs_you(records) -> list[dict]:
    items: list[dict] = []
    workers = await records.workers_list(include_removed=False)
    ready = await records.job_list(status="ready", limit=1) or await records.job_list(status="retry", limit=1)
    failed_jobs = await records.job_list(status="failed", limit=50)

    for worker in workers:
        # Only the adapters' own words, never a job's log (it can speak of logins for any reason), and
        # nothing older than the last login or test that worked.
        since = max((worker[f"{k}_at"] for k in ("login", "test")
                     if worker.get(f"{k}_status") == "done" and worker.get(f"{k}_at")), default=None)
        job_errors = [_text(e) for job in failed_jobs if job.get("worker_id") == worker.get("id")
                      and not (since and job.get("finished_at") and job["finished_at"] < since)
                      for e in (job.get("last_error"), (job.get("report") or {}).get("error"))]
        test = worker.get("test_result") if isinstance(worker.get("test_result"), dict) else {}
        test_error = worker.get("test_error") if worker.get("test_status") != "done" else None
        if looks_signed_out(_text(worker.get("last_error")), _text(test_error), _text(test.get("error")), *job_errors):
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

    names = {}
    if hasattr(records, "project_list"):
        projects = await records.project_list(include_archived=False)
        names = {p["id"]: p["name"] for p in projects}
        for pid, last in (await credential_refusals(records, projects)).items():
            items.append({
                "key": f"git-credential:{names[pid]}",
                "text": tr("The git credential of project {name} can no longer push; the remote said: {message}. {steps}",
                           name=names[pid], message=_text(last.get("message")) or tr("(no message)"),
                           steps=repair_steps(last.get("kind"))),
            })

    return items
