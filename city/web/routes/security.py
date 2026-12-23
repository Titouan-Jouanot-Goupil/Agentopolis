"""The Security page: open CVEs by severity, the last scans, patch runs and
backups, new releases of the pinned tools, the VM's pending reboot, and the
tester's runs, crash drills and findings.

The website has no Docker socket: Scan now, Patch now, Back up now and Roll
back queue a task that the security container runs; the Run buttons of the
tests queue one for the tester container. Pause tests stops the running test
at once.
"""

from __future__ import annotations

import json
import re

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from city.dispatcher.settings_watch import shown
from city.security.trivy import PIP_BUNDLED
from city.tester import drills as tester_drills
from city.tester import service as tester_service
from city.tester.layout import SHOTS
from city.tester.run import DRILLS_OFF_KEY, PAUSED_KEY
from city.web.pages import admin, checked_form, go, render
from city.notify_push import push_all, vapid_keys
from city.web.needs import needs_you
from city.web.i18n import tr


def masked_changes(entries: list) -> list:
    """settings.toml changes as the Security page shows them: secret-like values only as "(hidden)",
    even in entries recorded before the watch masked them itself."""
    out = []
    for e in entries:
        if isinstance(e, dict) and isinstance(e.get("values"), dict):
            e = {**e, "values": {k: {side: shown(k, (v or {}).get(side)) for side in ("old", "new")}
                                 for k, v in e["values"].items()}}
        out.append(e)
    return out

router = APIRouter()

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
VULNS_LIMIT = 300               # rows in the findings table, most serious first
TASKS = {"scan": "Scan now", "patch": "Patch now", "backup": "Back up now", "rollback": "Roll back the last patch run"}
SECURITY_KINDS = tuple(TASKS)
TEST_KINDS = tester_service.KINDS
TEST_RESULTS = {"ok": "passed", "findings": "findings", "failed": "failed", "skipped": "skipped", None: "running"}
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
    return tr("the VM (Debian packages)") if component == "vm" else component.removeprefix("image:")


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
    tasks_open = await records.stasks_open()
    vm = await records.state_get("vm_host")
    releases = []
    for r in await records.releases():
        state = tr("check failed") if r["error"] and not r["latest"] else tr("up to date")
        if r["latest"] and r["latest"] != r["installed"]:
            from city.security.releases import newer

            if newer(r["latest"], r["installed"]):
                ends = r["cooldown_ends"]
                state = (tr("{version} in cool-down until {day}", version=r["latest"], day=f"{ends:%Y-%m-%d}") if ends and ends > now
                         else tr("{version} can be adopted: bump the pin", version=r["latest"]))
        releases.append({**r, "state": state})
    city_release = await records.state_get("city_release") or {}
    city_release = ({**city_release, "cooldown_ends": _when(city_release.get("cooldown_ends"))}
                    if settings.city_update_repo and city_release.get("version") else None)
    return {
        "totals": totals, "components": components, "component": component,
        "component_label": component_label(component) if component else None,
        "vulns": await records.vulns_open(component, severities, limit=VULNS_LIMIT), "vulns_limit": VULNS_LIMIT,
        "component_total": sum(counts.get(component, {}).values()) if component else None,
        "patched": await records.vulns_patched_recent(7, 30),
        "scans": scans, "last_scan": last_scan,
        "runs": await records.patch_runs(10), "results": RESULTS,
        "tasks_open": [t for t in tasks_open if t["kind"] in SECURITY_KINDS],
        "tasks": [t for t in await records.stasks_recent(20) if t["kind"] in SECURITY_KINDS][:8],
        "task_names": TASKS,
        "backups": await records.backups_recent(14),
        "releases": releases,
        "city_release": city_release, "city_update_mode": settings.city_update_mode,
        "push_phones": len(await records.push_subscriptions()),
        "self_project": settings.city_self_project, "self_deploy": await records.state_get("self_deploy") or {},
        "last_night": await records.state_get("nightly_summary") or {},
        "self_publish": await records.state_get("self_publish") or {}, "publish_hours": settings.city_publish_after_hours,
        "city_update_notice": (await records.state_get("city_update_notice") or {}).get("message"),
        "vm": vm, "vm_at": _when(vm.get("at")) if vm else None,
        "settings_changes": masked_changes((await records.state_get("settings_changes") or {}).get("entries", [])[:50]),
        "paused": await records.claims_paused(),
        "nightly": next_nightly(settings.security_nightly_utc, now), "auto_patch": settings.security_auto_patch,
        "severities": SEVERITIES,
        "tests": await tests_view(records, settings, tasks_open),
        "needs_you": await needs_you(records),
    }


async def tests_view(records, settings, tasks_open: list[dict]) -> dict:
    last = await records.test_last()
    recent = await records.test_runs(15)
    history = await records.drill_history(2)
    drills = []
    for name in (*tester_drills.DRILLS, "reboot"):
        runs = history.get(name, [])
        drills.append({"name": name, "expected": tester_drills.EXPECTED[name], "runs": runs,
                       "twice": len(runs) == 2 and all(r["result"] == "ok" for r in runs)})
    return {
        "kinds": [{"kind": k, "title": tester_service.TITLES[k], "schedule": tester_service.schedule_text(k, settings),
                   "last": last.get(k)} for k in TEST_KINDS],
        "running": [r for r in recent if r["finished_at"] is None],
        "open": [t for t in tasks_open if t["kind"] in TEST_KINDS],
        "recent": recent, "drills": drills, "results": TEST_RESULTS,
        "findings": await records.findings_list("open", 200), "finding_counts": await records.findings_counts(),
        "resolved": await records.findings_list("resolved", 10),
        "paused": await records.state_get(PAUSED_KEY), "drills_off": await records.state_get(DRILLS_OFF_KEY),
        "public_url": bool(settings.public_url),
    }


@router.get("/security", response_class=HTMLResponse)
async def security_page(request: Request, component: str | None = None, note: str | None = None) -> Response:
    session = await admin(request)
    if component is not None and component != "vm" and not component.startswith("image:"):
        component = None
    return render(request, "security.html", session, v=await _view(request, component), pip_bundled=PIP_BUNDLED,
                  note={"queued": tr("Queued: the security service starts it within a few seconds."),
                        "test-queued": tr("Queued: the tester starts it within a few seconds."),
                        "paused": tr("Tests paused: the running one stops now, and none starts until you resume."),
                        "resumed": tr("Tests resumed."), "drills-on": tr("Crash drills are on again."),
                        "busy": tr("One of those is already waiting or running.")}.get(note or ""))


@router.get("/push/key")
async def push_key(request: Request):
    await admin(request)
    from fastapi.responses import JSONResponse
    return JSONResponse({"publicKey": (await vapid_keys(request.app.state.records))["public"]},
                        headers={"cache-control": "no-store"})


@router.post("/push/subscribe")
async def push_subscribe(request: Request):
    session = await admin(request)
    form = await checked_form(request, session)
    try:
        sub = json.loads(str(form.get("subscription", "")))
        endpoint = str(sub["endpoint"])
        keys = sub["keys"]
        p256dh, auth_key = str(keys["p256dh"]), str(keys["auth"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "invalid push subscription")
    if not endpoint.startswith("https://") or len(endpoint) > 4096 or len(p256dh) > 256 or len(auth_key) > 256:
        raise HTTPException(400, "invalid push subscription")
    await request.app.state.records.push_subscription_add(endpoint, p256dh, auth_key, session.admin_id)
    return {"ok": True}


@router.post("/push/unsubscribe")
async def push_unsubscribe(request: Request):
    session = await admin(request)
    form = await checked_form(request, session)
    endpoint = str(form.get("endpoint", ""))
    if len(endpoint) > 4096:
        raise HTTPException(400, "invalid endpoint")
    await request.app.state.records.push_subscription_delete(endpoint)
    return {"ok": True}


@router.post("/security/settings-changes/clear")
async def clear_settings_changes(request: Request):
    """The admin has seen the settings.toml changes: empty the list (the watch goes on)."""
    session = await admin(request)
    await checked_form(request, session)
    await request.app.state.records.state_set("settings_changes", {"entries": []})
    from city.web.pages import go
    return go(request, "/security#settings-changes")


@router.post("/push/test")
async def push_test(request: Request):
    session = await admin(request)
    await checked_form(request, session)
    res = await push_all(request.app.state.records, "Agentopolis test", "Phone notifications are working",
                         "/city/security")
    res = res if isinstance(res, dict) else {"phones": 0, "sent": 0, "failed": 0, "error": None}
    if not res["phones"]:
        message = tr("No phone is registered: open this page on your phone (in the installed app on iPhone) and press Enable first.")
    elif res["sent"]:
        message = tr("Test sent to {sent} phone(s).", sent=res['sent']) + (tr(" {failed} failed: {error}", failed=res['failed'], error=res['error']) if res["failed"] else "")
    else:
        message = tr("Sending failed for all {phones} phone(s): {error}", phones=res['phones'], error=res['error'] or 'unknown error')
    return {"ok": bool(res["sent"]), "message": message, **{k: res[k] for k in ("phones", "sent", "failed")}}


@router.get("/security/live", response_class=HTMLResponse)
async def security_live(request: Request) -> Response:
    """What runs now, polled while a task or patch run is open."""
    session = await admin(request)
    return render(request, "partials/security_live.html", session, v=await _view(request, None))


@router.get("/security/tests-live", response_class=HTMLResponse)
async def security_tests_live(request: Request) -> Response:
    """The Tests panel, polled while a test runs or waits."""
    session = await admin(request)
    records = request.app.state.records
    tests = await tests_view(records, request.app.state.settings, await records.stasks_open())
    return render(request, "partials/security_tests.html", session, v={"tests": tests})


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


@router.post("/security/test")
async def security_test(request: Request) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    records = request.app.state.records
    action = str(form.get("action", "run"))
    if action == "pause":
        await records.state_set(PAUSED_KEY, {"by": session.admin_name})
        return go(request, "/security?note=paused#tests")
    if action == "resume":
        await records.state_delete(PAUSED_KEY)
        return go(request, "/security?note=resumed#tests")
    if action == "drills-on":
        await records.state_delete(DRILLS_OFF_KEY)
        return go(request, "/security?note=drills-on#tests")
    kind = str(form.get("kind", ""))
    if kind not in TEST_KINDS:
        raise HTTPException(400, "unknown test")
    options = {}
    if kind == "drills" and str(form.get("only", "")) in tester_drills.DRILLS:
        options = {"only": [str(form.get("only"))]}
    tid = await records.stask_create(kind, session.admin_name, options)
    return go(request, "/security?note=" + ("test-queued" if tid else "busy") + "#tests")


@router.get("/security/tests/{run_id}", response_class=HTMLResponse)
async def test_run_page(request: Request, run_id: int) -> Response:
    session = await admin(request)
    run = await request.app.state.records.test_run(run_id)
    if not run:
        raise HTTPException(404, "no such test run")
    return render(request, "security_test.html", session, run=run, results=TEST_RESULTS,
                  title=tester_service.TITLES.get(run["kind"], run["kind"]))


@router.get("/security/tests/{run_id}/shots/{name}")
async def test_run_shot(request: Request, run_id: int, name: str) -> Response:
    """A screenshot of the last layout check."""
    await admin(request)
    path = SHOTS / str(run_id) / "out" / name
    if not re.fullmatch(r"\d{2,3}-\d{3,4}\.jpg", name) or not path.is_file():
        raise HTTPException(404, "no such screenshot (only the last layout check keeps its own)")
    return FileResponse(path, media_type="image/jpeg", headers={"cache-control": "private, max-age=3600"})


@router.get("/security/runs/{run_id}", response_class=HTMLResponse)
async def patch_run_page(request: Request, run_id: int) -> Response:
    session = await admin(request)
    run = await request.app.state.records.patch_run(run_id)
    if not run:
        raise HTTPException(404, "no such patch run")
    return render(request, "security_run.html", session, run=run, results=RESULTS)
