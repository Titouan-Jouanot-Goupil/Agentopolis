"""The Security page: open CVEs by severity, the last scans, patch runs and
backups, new releases of the pinned tools, and the VM's pending reboot.

The website has no Docker socket: Scan now, Patch now, Back up now and Roll
back queue a task that the security container runs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from city.security.trivy import PIP_BUNDLED
from city.web.pages import admin, checked_form, go, render

router = APIRouter()

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
VULNS_LIMIT = 300               # rows in the findings table, most serious first
TASKS = {"scan": "Scan now", "patch": "Patch now", "backup": "Back up now", "rollback": "Roll back the last patch run"}
RESULTS = {
    "ok": "rolled out", "nothing": "nothing to patch", "refused": "refused (more serious findings)",
    "rolled_back": "rolled back", "failed": "failed", None: "running",
}


def next_nightly(at: str, now: datetime) -> datetime:
    hh, mm = (int(x) for x in at.split(":"))
    start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return start if start > now else start + timedelta(days=1)


def _when(text) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def component_label(component: str) -> str:
    return "the VM (Debian packages)" if component == "vm" else component.removeprefix("image:")


async def _view(request: Request, component: str | None) -> dict:
    records = request.app.state.records
    settings = request.app.state.settings
    counts = await records.vulns_counts()
    totals = {s: sum(c.get(s, 0) for c in counts.values()) for s in SEVERITIES}
    scans = await records.scans_recent(5)
    last_scan = scans[0] if scans else None
    components = []
    summary = (last_scan or {}).get("summary") or {}
    for comp in sorted(set(counts) | {k for k in summary if k == "vm" or k.startswith("image:")},
                       key=lambda c: (c != "vm", c)):
        info = summary.get(comp) or {}
        components.append({"id": comp, "label": component_label(comp), "counts": counts.get(comp, {}),
                           "fixable": info.get("fixable"), "error": info.get("error")})
    severities = None if component else ["CRITICAL", "HIGH"]
    now = datetime.now(UTC)
    vm = await records.state_get("vm_host")
    releases = []
    for r in await records.releases():
        state = "check failed" if r["error"] and not r["latest"] else "up to date"
        if r["latest"] and r["latest"] != r["installed"]:
            from city.security.releases import newer

            if newer(r["latest"], r["installed"]):
                ends = r["cooldown_ends"]
                state = (f"{r['latest']} in cool-down until {ends:%Y-%m-%d}" if ends and ends > now
                         else f"{r['latest']} can be adopted: bump the pin")
        releases.append({**r, "state": state})
    return {
        "totals": totals, "components": components, "component": component,
        "component_label": component_label(component) if component else None,
        "vulns": await records.vulns_open(component, severities, limit=VULNS_LIMIT), "vulns_limit": VULNS_LIMIT,
        "component_total": sum(counts.get(component, {}).values()) if component else None,
        "patched": await records.vulns_patched_recent(7, 30),
        "scans": scans, "last_scan": last_scan,
        "runs": await records.patch_runs(10), "results": RESULTS,
        "tasks_open": await records.stasks_open(), "tasks": await records.stasks_recent(8), "task_names": TASKS,
        "backups": await records.backups_recent(14),
        "releases": releases,
        "vm": vm, "vm_at": _when(vm.get("at")) if vm else None,
        "paused": await records.claims_paused(),
        "nightly": next_nightly(settings.security_nightly_utc, now), "auto_patch": settings.security_auto_patch,
        "severities": SEVERITIES,
    }


@router.get("/security", response_class=HTMLResponse)
async def security_page(request: Request, component: str | None = None, note: str | None = None) -> Response:
    session = await admin(request)
    if component is not None and component != "vm" and not component.startswith("image:"):
        component = None
    return render(request, "security.html", session, v=await _view(request, component), pip_bundled=PIP_BUNDLED,
                  note={"queued": "Queued: the security service starts it within a few seconds.",
                        "busy": "One of those is already waiting or running."}.get(note or ""))


@router.get("/security/live", response_class=HTMLResponse)
async def security_live(request: Request) -> Response:
    """What runs now, polled while a task is open."""
    session = await admin(request)
    return render(request, "partials/security_live.html", session, v=await _view(request, None))


@router.post("/security/task")
async def security_task(request: Request) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    kind = str(form.get("kind", ""))
    if kind not in TASKS:
        raise HTTPException(400, "unknown task")
    options = {"force": True} if kind == "patch" and form.get("force") == "1" else {}
    if kind == "rollback" and form.get("confirm") != "1":
        raise HTTPException(400, "tick the box to confirm the rollback")
    tid = await request.app.state.records.stask_create(kind, session.admin_name, options)
    return go(request, "/security?note=" + ("queued" if tid else "busy"))


@router.get("/security/runs/{run_id}", response_class=HTMLResponse)
async def patch_run_page(request: Request, run_id: int) -> Response:
    session = await admin(request)
    run = await request.app.state.records.patch_run(run_id)
    if not run:
        raise HTTPException(404, "no such patch run")
    return render(request, "security_run.html", session, run=run, results=RESULTS)
