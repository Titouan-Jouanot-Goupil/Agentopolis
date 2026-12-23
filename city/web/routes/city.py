"""The City page: the live map of services and workers (polled every 2 s), the
banner on every page, pausing the whole city, each service's page (live log,
24-hour charts, Restart), and the previews of each job's version of a site.

The website has no Docker socket: the dispatcher samples Docker every 2 s
(city.dispatcher.live) and this page reads its last snapshot. A Restart is a
task in the shared queue, which the dispatcher takes.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import mimetypes
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from city import fullstop
from city.web import citymap, localtime, maplayout
from city.web.map_designs import designs as map_designs
from city.web.needs import needs_you
from city.web.pages import admin, checked_form, fmt_ago, go, render, signed_in
from city.web.i18n import tr

router = APIRouter()

PREVIEW_HOURS = 12           # a preview link works this long (its files load without the session cookie)
PREVIEW_CSP = ("sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads; "
               "default-src 'self' https: data: blob: 'unsafe-inline' 'unsafe-eval'; "
               "frame-ancestors 'self'; base-uri 'self'; form-action 'none'; object-src 'none'")


async def _city_rows(records) -> dict:
    """What the live map reads: the same rows for every viewer."""
    return {"live": await records.live_get(), "workers": await records.workers_list(include_removed=False),
            "claimed": await records.jobs_running_brief(), "counts": await records.job_counts(),
            "ideas": await records.ideas_to_decide_count(), "claims": await records.claims_paused(),
            "city": await records.city_paused(), "projects": await records.project_list(include_archived=False),
            "open": await records.jobs_open(), "questions": await records.jobs_questions_brief(),
            "restarts": [t for t in await records.stasks_open() if t["kind"] == "restart"]}


async def city_rows(request: Request) -> dict:
    """One reading for everybody who watches the map, renewed every live_cache_seconds."""
    state = request.app.state
    if not state.live_cache_seconds:
        return await _city_rows(state.records)
    if not hasattr(state, "live_lock"):
        state.live_lock, state.live_rows = asyncio.Lock(), (0.0, {})
    async with state.live_lock:
        if time.monotonic() - state.live_rows[0] > state.live_cache_seconds:
            state.live_rows = (time.monotonic(), await _city_rows(state.records))
        return state.live_rows[1]


def for_member(rows: dict) -> dict:
    """A member sees that the city lives, not what it works on: no title, log line, error,
    question, project name or service detail."""
    names = {p["id"]: tr("Project {letter}", letter=maplayout.letter(i)) for i, p in enumerate(rows["projects"])}
    return {**rows, "claimed": [{**j, "title": tr("a job"), "log_tail": ""} for j in rows["claimed"]],
            "workers": [{**w, "last_error": ""} for w in rows["workers"]],
            "projects": [{**p, "name": names[p["id"]]} for p in rows["projects"]],
            "open": [{**j, "title": tr("a job")} for j in rows["open"]], "questions": [], "restarts": [],
            "live": {**(rows["live"] or {}), "errors": []},
            "city": {**rows["city"], "by": tr("an admin")} if rows["city"] else rows["city"]}


async def live_context(request: Request, session) -> dict:
    """The live block: refreshed every 2 seconds."""
    if request.app.state.records is None:
        return {"v": None, "counts": {}, "projects": [], "questions": [], "city_paused": None,
                "map_designs": map_designs(), "design": None}
    rows = await city_rows(request)
    member = getattr(session, "role", "admin") != "admin"
    if member:
        rows = for_member(rows)
    counts = {**rows["counts"], "ideas": rows["ideas"]}
    titles = {j["id"]: (j["title"], j["log_tail"] or "") for j in rows["claimed"]}
    v = citymap.city_view(rows["live"], rows["workers"], titles, ready_jobs=counts.get("ready", 0)
                          + counts.get("retry", 0), claims=rows["claims"], city=rows["city"])
    # A refresh names the design on the screen: the other pictures are not drawn for nothing.
    wanted = request.query_params.get("design")
    all_designs = map_designs()
    design = wanted if wanted in {d["slug"] for d in all_designs} else None
    v["map"] = maplayout.scene(v, rows["projects"], {j["id"]: j["project_id"] for j in rows["claimed"]}, rows["open"],
                            midnight=localtime.local(datetime.now(UTC)).replace(hour=0, minute=0, second=0, microsecond=0))
    return {"v": v, "counts": counts, "claims_paused": rows["claims"], "city_paused": rows["city"],
            "map_designs": all_designs, "design": design, "projects": rows["projects"],
            "questions": rows["questions"], "restarts": rows["restarts"]}


async def home_context(request: Request, session) -> dict:
    ctx = await live_context(request, session)
    records = request.app.state.records
    if records is None or getattr(session, "role", "admin") != "admin":
        return ctx
    return {**ctx, "full_stop": await full_stop_context(records, request), "needs_you": await needs_you(records)}


async def full_stop_context(records, request: Request) -> dict:
    """The Full stop box: the host timer's heartbeat, an open task, the last full stop."""
    now = datetime.now(UTC)
    open_task = next((t for t in await records.stasks_open() if t["kind"] == "full_stop"), None)
    last = await records.state_get(fullstop.STATE_KEY) or {}
    return {"timer_ok": fullstop.timer_ok(now), "open": open_task,
            "last": {k: last.get(k) for k in ("wake_at", "stopped_at", "back_at")} if last.get("wake_at") else None,
            "error": request.query_params.get("full_stop_error", "")[:200],
            "now": now.strftime("%H:%M"), "min": (now + fullstop.MIN_AHEAD).strftime("%Y-%m-%dT%H:%M"),
            "max": (now + fullstop.MAX_AHEAD).strftime("%Y-%m-%dT%H:%M")}


@router.post("/full-stop")
async def city_full_stop(request: Request) -> Response:
    """Ask the security service to stop every city container until the wake time (UTC)."""
    session = await admin(request)
    form = await checked_form(request, session)
    records = request.app.state.records
    now = datetime.now(UTC)

    def refuse(why: str) -> Response:
        return go(request, "/?full_stop_error=" + quote(why) + "#full-stop")

    if str(form.get("confirm", "")).strip() != fullstop.CONFIRM:
        return refuse(tr("type {CONFIRM} to confirm", CONFIRM=fullstop.CONFIRM))
    try:
        when = fullstop.parse_wake(str(form.get("wake_at", "")))
    except ValueError:
        return refuse(tr("pick a wake date and time"))
    why = fullstop.check_wake(when, now)
    if why:
        return refuse(why)
    if not fullstop.timer_ok(now) and str(form.get("confirm_no_timer", "")).strip() != fullstop.CONFIRM_NO_TIMER:
        return refuse(tr("the wake timer is not running: type {CONFIRM_NO_TIMER} to stop anyway", CONFIRM_NO_TIMER=fullstop.CONFIRM_NO_TIMER))
    if await records.patch_running():
        return refuse(tr("a patch run is running: try again after it"))
    task = await records.stask_create("full_stop", session.admin_name, {"wake_at": when.astimezone(UTC).isoformat()})
    if task is None:
        return refuse(tr("a full stop is already on its way"))
    return go(request, "/#full-stop")


@router.get("/live", response_class=HTMLResponse)
async def city_live(request: Request) -> Response:
    session = await signed_in(request)          # members see the live map too (it has no forms)
    return render(request, "partials/city_live.html", session, **await live_context(request, session))


@router.get("/banner", response_class=HTMLResponse)
async def banner(request: Request) -> Response:
    session = await admin(request)
    records = request.app.state.records
    items: list[str] = []
    activity: list[dict[str, str]] = []
    if records is not None:
        workers = await records.workers_list(include_removed=False)
        v = citymap.city_view(await records.live_get(), workers, {})
        items = citymap.problems(v, request.app.state.settings.incident_minutes)
        city = await records.city_paused()
        if city:
            items.append(tr("The city is paused by {by}: no job starts until it is resumed.", by=city.get('by')))
        patch = await records.patch_running()
        if patch:
            images = ", ".join(i.get("image", "") for i in patch.get("images", []) if i.get("image"))
            images = images or "preparing"
            activity.append({
                "text": tr("Deploying city images (patch run #{id}, {trigger}, started {started_at}): {images}", id=patch['id'], trigger=patch['trigger'], started_at=fmt_ago(patch['started_at']), images=images),
                "href": f"/security/runs/{patch['id']}",
            })
        tasks = await records.stasks_open()
        for task in tasks:
            if task["kind"] == "patch" and patch:
                continue
            since = task.get("started_at") if task["status"] == "running" else task.get("created_at")
            activity.append({"text": tr("{capitalize} task {status} since {since}", capitalize=task['kind'].capitalize(), status=task['status'], since=fmt_ago(since)),
                             "href": "/security"})
    # A problem is spoken once by a screen reader, not at each refresh: the page sends back what it shows.
    spoken = hashlib.sha256(re.sub(r"\d+", "", "|".join(items)).encode()).hexdigest()[:12] if items else ""
    return render(request, "partials/banner.html", session, items=items, activity=activity, spoken=spoken,
                  news=bool(items) and request.query_params.get("spoken") != spoken)


@router.post("/pause")
async def city_pause(request: Request) -> Response:
    """No job or preview build starts; running jobs finish."""
    session = await admin(request)
    await checked_form(request, session)
    await request.app.state.records.city_pause(session.admin_name)
    return go(request, "/")


@router.post("/resume")
async def city_resume(request: Request) -> Response:
    session = await admin(request)
    await checked_form(request, session)
    await request.app.state.records.city_resume()
    return go(request, "/")


async def _service(request: Request, name: str) -> tuple[dict | None, dict]:
    records = request.app.state.records
    workers = await records.workers_list(include_removed=False)
    v = citymap.city_view(await records.live_get(), workers, {}, claims=await records.claims_paused())
    s = next((x for x in v["services"] if x["name"] == name), None)
    return s, v


@router.get("/services/{name}", response_class=HTMLResponse)
async def service_page(request: Request, name: str) -> Response:
    session = await admin(request)
    s, v = await _service(request, name)
    if s is None:
        return Response("Not found", status_code=404)
    records = request.app.state.records
    rows = await records.live_minutes_for("service", name)
    return render(request, "service.html", session, s=s, v=v, chart=citymap.chart(rows),
                  logs=((await records.live_get("live_logs")) or {}).get(name) or [],
                  restarts=[t for t in await records.stasks_recent(20) if t["kind"] == "restart"
                            and (t.get("options") or {}).get("service") == name][:5])


@router.get("/services/{name}/live", response_class=HTMLResponse)
async def service_live(request: Request, name: str) -> Response:
    session = await admin(request)
    s, v = await _service(request, name)
    if s is None:
        return Response("Not found", status_code=404)
    logs = ((await request.app.state.records.live_get("live_logs")) or {}).get(name) or []
    return render(request, "partials/service_live.html", session, s=s, v=v, logs=logs)


@router.post("/services/{name}/restart")
async def service_restart(request: Request, name: str) -> Response:
    session = await admin(request)
    await checked_form(request, session)
    s, _ = await _service(request, name)
    if s is None:
        return Response("Not found", status_code=404)
    records = request.app.state.records
    if await records.stask_create("restart", session.admin_name, {"service": name}) is None:
        return go(request, f"/services/{name}?error=a+restart+is+already+waiting")
    await records.notify("restart")
    return go(request, f"/services/{name}")


# ---------- previews ----------

def preview_token(key: bytes, job_id: int, expires: int) -> str:
    sig = hmac.new(key, f"preview:{job_id}:{expires}".encode(), hashlib.sha256).hexdigest()[:40]
    return f"{expires}-{sig}"


def preview_token_ok(key: bytes, job_id: int, token: str, now: float | None = None) -> bool:
    exp, _, _ = token.partition("-")
    if not exp.isdigit() or int(exp) < (now or time.time()):
        return False
    return hmac.compare_digest(token, preview_token(key, job_id, int(exp)))


def preview_url(request: Request, job_id: int) -> str:
    expires = int(time.time()) + PREVIEW_HOURS * 3600
    token = preview_token(request.app.state.preview_key, job_id, expires)
    return f"{request.app.state.settings.base_path}/preview/{job_id}/{token}/"


@router.get("/preview/{job_id}/")
async def preview_start(request: Request, job_id: int) -> Response:
    """Signed in: off to a link that works for PREVIEW_HOURS. Its pages are sandboxed
    (an origin of their own), so their files load without the session cookie."""
    await admin(request)
    return RedirectResponse(preview_url(request, job_id), status_code=303, headers=preview_headers())


# A framework built with $CITY_PREVIEW_BASE (/city/preview/<job>/) links its files there,
# without the signed part a sandboxed page needs (it sends no cookie). Text files get the
# signed base instead, as if the site had been built with it: links, assets and a router's
# base all agree.
SIGNED_TYPES = {"text/html", "text/css", "text/javascript", "application/javascript", "application/json",
                "application/manifest+json", "image/svg+xml", "application/xml", "text/xml", "text/plain"}
SIGNED_MAX = 20 * 1024 * 1024


def signed_body(target: Path, media: str, plain_base: str, signed_base: str) -> bytes | None:
    """The file with its preview base signed, or None to send it as it is."""
    if media not in SIGNED_TYPES or target.stat().st_size > SIGNED_MAX:
        return None
    data = target.read_bytes()
    out = data
    for plain, signed in ((plain_base, signed_base),
                          (plain_base.replace("/", "\\/"), signed_base.replace("/", "\\/"))):   # JSON's \/
        out = out.replace(plain.encode(), signed.encode())
    return out if out != data else None


def preview_file_response(target: Path, status: int, plain_base: str, signed_base: str,
                          media: str | None = None) -> Response:
    media = media or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    body = signed_body(target, media, plain_base, signed_base)
    if body is None:
        return FileResponse(target, status_code=status, headers=preview_headers(), media_type=media)
    return Response(body, status_code=status, headers=preview_headers(), media_type=media)


def preview_headers() -> dict:
    return {"content-security-policy": PREVIEW_CSP, "referrer-policy": "no-referrer",
            "x-content-type-options": "nosniff", "cache-control": "private, no-store",
            "x-frame-options": "SAMEORIGIN",
            "cross-origin-resource-policy": "cross-origin",
            "access-control-allow-origin": "*"}


@router.get("/preview/{job_id}/{token}/{path:path}")
async def preview_file(request: Request, job_id: int, token: str, path: str) -> Response:
    if not preview_token_ok(request.app.state.preview_key, job_id, token):
        return Response("This preview link expired or is not valid: open the preview again from the job's page.",
                        status_code=403, media_type="text/plain", headers=preview_headers())
    root = (Path(request.app.state.settings.previews_dir) / str(job_id)).resolve()
    target = (root / path).resolve()
    if root not in (target, *target.parents) or not root.is_dir():
        return Response("Not found", status_code=404, headers=preview_headers())
    if target.is_dir():
        if path and not path.endswith("/"):
            return RedirectResponse(f"{request.url.path}/", status_code=301, headers=preview_headers())
        target = target / "index.html"
    base = request.app.state.settings.base_path
    plain, signed = f"{base}/preview/{job_id}/", f"{base}/preview/{job_id}/{token}/"
    if not target.is_file() and (root / "404.html").is_file():
        return preview_file_response(root / "404.html", 404, plain, signed, "text/html")
    if not target.is_file():
        return Response("Not found", status_code=404, headers=preview_headers())
    return preview_file_response(target, 200, plain, signed)


def preview_age(p: dict | None) -> str:
    if not p or not p.get("finished_at"):
        return ""
    return citymap.duration((datetime.now(UTC) - p["finished_at"]).total_seconds())
