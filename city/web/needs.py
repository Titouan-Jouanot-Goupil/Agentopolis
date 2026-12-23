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


def signed_out_workers(workers: list[dict], failed_jobs: list[dict]) -> list[dict]:
    """Only the adapters' own words, never a job's log (it can speak of logins for any reason), and
    nothing older than the last login or test that worked."""
    items = []
    for worker in workers:
        since = max((worker[f"{k}_at"] for k in ("login", "test")
                     if worker.get(f"{k}_status") == "done" and worker.get(f"{k}_at")), default=None)
        said = [_text(e) for job in failed_jobs if job.get("worker_id") == worker.get("id")
                and not (since and job.get("finished_at") and job["finished_at"] < since)
                for e in (job.get("last_error"), (job.get("report") or {}).get("error"))]
        test = worker.get("test_result") if isinstance(worker.get("test_result"), dict) else {}
        test_error = worker.get("test_error") if worker.get("test_status") != "done" else None
        if looks_signed_out(_text(worker.get("last_error")), _text(test_error), _text(test.get("error")), *said):
            items.append({
                "key": f"worker-login:{worker['slug']}",
                "text": tr("Log in to {name} again on the Workers page, then test its login.", name=worker['name'])})
    return items


def nobody_can_work(workers: list[dict]) -> list[dict]:
    """Ready jobs wait and every worker that could take one sleeps or is in error."""
    enabled = [w for w in workers
               if (w.get("config") or {}).get("enabled", True)
               and w["status"] not in ("removed", "locked", "disabled")
               and w.get("adapter") != "drill"]
    if not enabled or any(w["status"] not in ("sleeping", "error") for w in enabled):
        return []
    until = [str(at) for w in enabled if w["status"] == "sleeping"
             and (at := w.get("resets_at") or w.get("available_at"))]
    if any(w["status"] == "error" for w in enabled):
        action = tr("Fix the worker errors")
        when = tr("; sleeping workers wake by {until}", until=max(until)) if until else ""
    else:
        action = tr("Wait until {until}", until=max(until)) if until else tr("Wait for the sleeping workers to wake")
        when = ""
    return [{"key": "all-workers-unavailable",
             "text": tr("{action}; ready jobs are waiting{when}.", action=action, when=when)}]


def failing_reviews(reviews: list[dict]) -> list[dict]:
    last = reviews[:3]
    if len(last) < 3 or any(r["status"] not in ("failed", "limit") for r in last):
        return []
    if not (any(r["status"] == "limit" for r in last) or LIMIT_RE.search(" ".join(_text(r.get("error")) for r in last))):
        return []
    return [{"key": "planner-reviews-failed",
             "text": tr("Sign in to Claude on the Planner page or wait for the Pro limit to reset.")}]


def failing_patches(runs: list[dict], disk_low) -> list[dict]:
    items = []
    if len(runs) >= 2 and all(r["result"] == "failed" for r in runs[:2]):
        items.append({"key": "patch-failed-twice",
                      "text": tr("Open the failed patch run on the Security page, fix it, and retry Patch now.")})
    if disk_low and isinstance(disk_low, dict):
        items.append({
            "key": "patch-disk-low",
            "text": tr("The last patch run was refused: only {free} GB free on the disk (minimum {min_gb} GB). Free disk space (see Docker images and build cache) and retry Patch now on the Security page, or lower patch_min_free_gb in settings.",
                       free=disk_low.get("free_gb", "?"), min_gb=disk_low.get("min_gb", 10))})
    return items


async def refused_credentials(records) -> list[dict]:
    projects = await records.project_list(include_archived=False)
    names = {p["id"]: p["name"] for p in projects}
    return [{"key": f"git-credential:{names[pid]}",
             "text": tr("The git credential of project {name} can no longer push; the remote said: {message}. {steps}",
                        name=names[pid], message=_text(last.get("message")) or tr("(no message)"),
                        steps=repair_steps(last.get("kind")))}
            for pid, last in (await credential_refusals(records, projects)).items()]


async def needs_you(records) -> list[dict]:
    """What only an admin can put right, for the City and Security pages. Records may be a
    test's partial stand-in: a question it cannot answer is skipped."""
    async def ask(name: str, *args, default=None):
        return await getattr(records, name)(*args) if hasattr(records, name) else default
    workers = await records.workers_list(include_removed=False)
    waiting = await records.job_list(status="ready", limit=1) or await records.job_list(status="retry", limit=1)
    return [*signed_out_workers(workers, await records.job_list(status="failed", limit=50)),
            *(nobody_can_work(workers) if waiting else []),
            *failing_reviews(await ask("reviews_recent", 3, default=[])),
            *failing_patches(await ask("patch_runs", 2, default=[]), await ask("state_get", "patch_disk_low")),
            *(await refused_credentials(records) if hasattr(records, "project_list") else [])]
