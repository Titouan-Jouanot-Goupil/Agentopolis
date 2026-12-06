"""Jobs: list, details with the report and the live log, retry and cancel.
Accepting a job (and merging its branch) arrives with the planner, phase 4."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.web.pages import admin, checked_form, go, render

router = APIRouter()

STATUSES = ("ready", "waiting_input", "claimed", "in_review", "accepted", "retry", "split", "failed", "cancelled")
LIVE = ("ready", "retry", "claimed")


@router.get("/jobs", response_class=HTMLResponse)
async def jobs(request: Request) -> Response:
    session = await admin(request)
    status = request.query_params.get("status")
    if status not in STATUSES:
        status = None
    records = request.app.state.records
    rows = await records.job_list(status=status)
    return render(request, "jobs.html", session, jobs=rows, current=status, statuses=STATUSES,
                  counts=await records.job_counts())


async def _job(request: Request, job_id: int):
    return await request.app.state.records.job_get(job_id)


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_page(request: Request, job_id: int) -> Response:
    session = await admin(request)
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    events = await request.app.state.records.events_for_job(job_id)
    return render(request, "job.html", session, job=job, events=events, live=job["status"] in LIVE)


@router.get("/jobs/{job_id}/live", response_class=HTMLResponse)
async def job_live(request: Request, job_id: int) -> Response:
    """The status, report and log block, polled every 2 s while the job may change."""
    session = await admin(request)
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    resp = render(request, "partials/job_live.html", session, job=job, live=job["status"] in LIVE)
    if job["status"] not in LIVE and request.headers.get("hx-request"):
        resp.headers["HX-Refresh"] = "true"     # the job settled: reload once for the actions and events
    return resp


@router.post("/jobs/{job_id}/{action}")
async def job_action(request: Request, job_id: int, action: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    records = request.app.state.records
    if await _job(request, job_id) is None:
        return Response("Not found", status_code=404)
    if action == "retry":
        feedback = str(form.get("feedback", "")).strip()[:10_000]
        await records.job_retry(job_id, feedback or None)
    elif action == "cancel":
        await records.job_cancel(job_id)
    elif action == "accept":
        await records.job_accept(job_id, session.admin_name)
    else:
        return Response("Not found", status_code=404)
    return go(request, f"/jobs/{job_id}")
