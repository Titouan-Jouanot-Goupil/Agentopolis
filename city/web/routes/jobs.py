"""Jobs: list, details with the report, the live log, the diff and the preview;
answer a job's questions, accept, retry and cancel."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city import forecast
from city.web import citymap
from city.web.pages import admin, checked_form, go, local_next, render
from city.web.routes.projects import CAPABILITIES
from city.web.routes.city import preview_url

router = APIRouter()

STATUSES = ("ready", "waiting_input", "claimed", "in_review", "accepted", "retry", "split", "failed", "cancelled")
LIVE = ("ready", "retry", "claimed")
# The idea report's sections, under the names workers use for them.
IDEA_REPORT_LABELS = {
    "title": "title", "idea": "title", "name": "title",
    "why it helps": "why", "why it matters": "why", "why": "why", "rationale": "why", "motivation": "why",
    "benefit": "why", "benefits": "why", "problem": "why",
    "files involved": "files", "files": "files", "files to change": "files", "files touched": "files",
    "affected files": "files", "where": "files",
    "done criteria": "done", "done when": "done", "acceptance criteria": "done", "definition of done": "done",
    "done": "done",
    "size": None, "effort": None, "estimate": None,
}
_LABELS = "|".join(sorted((re.escape(k) for k in IDEA_REPORT_LABELS), key=len, reverse=True))
# "Title: x", "**Title:** x", "- **Title**: x", "## Title", "##Title", "### Why it matters:", "**Done criteria**"
IDEA_LABEL_RE = re.compile(
    rf"^\s*(?:[-*]\s+)?(?P<hashes>#{{1,6}}\s*)?(?P<b1>\*\*|__)?(?P<label>{_LABELS})\s*(?P<b2>\*\*|__)?"
    rf"\s*(?P<colon>:)?\s*(?:\*\*|__)?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)


def _idea_label(line: str) -> tuple[str | None, str] | None:
    """(section, text after the label) when the line starts a section, else None. A bare
    word at the start of a sentence is not a label: it needs a heading, bold or a colon."""
    match = IDEA_LABEL_RE.match(line)
    if not match:
        return None
    rest = match.group("rest").strip()
    marked = match.group("hashes") or (match.group("b1") and match.group("b2")) or match.group("colon")
    if not marked or (match.group("hashes") is None and not match.group("colon") and rest):
        return None                             # "**Title** of the page ..." is a sentence, not a label
    return IDEA_REPORT_LABELS[match.group("label").lower()], rest


def idea_conversion_fields(summary: str) -> dict[str, str]:
    """Turn the structured idea report into editable work-job fields."""
    parts: dict[str, list[str]] = {}
    current: str | None = None
    skipping = False
    for line in summary.splitlines():
        found = _idea_label(line)
        if found:
            current, rest = found
            skipping = current is None                  # size/effort: not a job field
            if current:
                parts[current] = [rest] if rest else []
        elif current and not skipping:
            parts[current].append(line)

    values = {key: "\n".join(lines).strip() for key, lines in parts.items()}
    title = values.get("title", "")
    why = values.get("why", "")
    done = values.get("done", "")
    complete_report = all(values.get(key) for key in ("title", "why", "files", "done"))
    return {
        "title": title,
        "goal": f"{title}\n\n{why}" if complete_report else summary,
        "context": values.get("files", ""),
        "done_criteria": f"{done}\n\nRun the project's tests and report the counts." if done else "",
    }


@router.get("/jobs", response_class=HTMLResponse)
async def jobs(request: Request) -> Response:
    session = await admin(request)
    status = request.query_params.get("status")
    records = request.app.state.records
    q = request.query_params.get("q", "").strip()[:200]
    pid = request.query_params.get("project", "")
    project_id = int(pid) if pid.isdigit() and len(pid) < 18 else None
    if status == "ideas":                       # ideas written by a worker, waiting for the admin's decision
        rows = await records.ideas_to_decide()
    else:
        if status not in STATUSES:
            status = None
        rows = await records.job_list(status=status, project_id=project_id, q=q or None)
    return render(request, "jobs.html", session, jobs=rows, current=status, statuses=STATUSES,
                  q=q, project_id=project_id, projects=await records.project_list(),
                  forecasts=await forecast.for_queue(records, rows),
                  counts=await records.job_counts(), ideas_count=await records.ideas_to_decide_count())


async def _job(request: Request, job_id: int):
    return await request.app.state.records.job_get(job_id)


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job_page(request: Request, job_id: int) -> Response:
    session = await admin(request)
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    records = request.app.state.records
    events = await records.events_for_job(job_id)
    diff = await records.job_diff_get(job_id)
    project = await records.project_get(job["project_id"])
    return render(request, "job.html", session, job=job, events=events, live=job["status"] in LIVE,
                  diff=diff, diff_lines=citymap.diff_lines(diff["diff"]) if diff else [], project=project,
                  preview=await records.preview_get(job_id), box=await _box(request, job),
                  forecast=await forecast.for_job(records, job, project))


async def _box(request: Request, job: dict) -> dict | None:
    """The job's container right now, from the dispatcher's live sample."""
    if job["status"] != "claimed":
        return None
    live = await request.app.state.records.live_get()
    if not live or live.get("age_s", 99) > citymap.STALE_SECONDS:
        return None
    entry = (live.get("jobs") or {}).get(str(job["id"]))
    if not entry:
        return None
    import time

    now = time.time()
    return {"transmitting": bool(entry.get("moved_at") and now - float(entry["moved_at"]) <= citymap.MOVED_SECONDS),
            "rx": citymap.rate(entry.get("rx_bps")), "tx": citymap.rate(entry.get("tx_bps")),
            "cpu": entry.get("cpu_pct"), "mem": entry.get("mem"), "mem_limit": entry.get("mem_limit"),
            "quiet": citymap.duration(now - float(entry["output_at"])) if entry.get("output_at") else "",
            "quiet_s": now - float(entry["output_at"]) if entry.get("output_at") else 0,
            "container": entry.get("container")}


@router.get("/jobs/{job_id}/live", response_class=HTMLResponse)
async def job_live(request: Request, job_id: int) -> Response:
    """The status, report and log block, polled every 2 s while the job may change."""
    session = await admin(request)
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    records = request.app.state.records
    resp = render(request, "partials/job_live.html", session, job=job, live=job["status"] in LIVE,
                  box=await _box(request, job),
                  forecast=await forecast.for_job(records, job, await records.project_get(job["project_id"])))
    if job["status"] not in LIVE and request.headers.get("hx-request"):
        resp.headers["HX-Refresh"] = "true"     # the job settled: reload once for the actions and events
    return resp


@router.get("/jobs/{job_id}/turn-into-job", response_class=HTMLResponse)
async def turn_into_job_form(request: Request, job_id: int) -> Response:
    session = await admin(request)
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    if job.get("kind") != "idea" or job["status"] != "in_review":
        return Response("Only an idea in review can become a job", status_code=400)
    summary = str((job.get("report") or {}).get("summary") or "")
    return render(request, "idea_to_job.html", session, job=job, capabilities=CAPABILITIES, fields=idea_conversion_fields(summary))


@router.post("/jobs/{job_id}/{action}")
async def job_action(request: Request, job_id: int, action: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    records = request.app.state.records
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    if action in ("turn-into-job", "dismiss") and job.get("kind") != "idea":
        return Response("Only idea jobs can use this action", status_code=400)
    if action in ("turn-into-job", "dismiss") and job["status"] != "in_review":
        return Response("Only ideas in review can use this action", status_code=400)
    if action == "answer":
        questions = job.get("questions") or []
        answers = [str(form.get(f"answer_{i}", "")).strip()[:10_000] for i in range(len(questions))]
        if not questions or job["status"] != "waiting_input":
            return go(request, f"/jobs/{job_id}")
        if not all(answers):
            return go(request, f"/jobs/{job_id}?error=Answer+every+question+(write+%22I+don%27t+know%22+if+so)")
        await records.job_answer(job_id, answers, session.admin_name)
    elif action == "preview":
        project = await records.project_get(job["project_id"])
        if project.get("output_dir") is None:
            return go(request, f"/jobs/{job_id}?error=Set+the+project%27s+preview+settings+first")
        if not job.get("branch"):
            return go(request, f"/jobs/{job_id}?error=The+job+has+no+branch+yet")
        await records.preview_request(job_id, session.admin_name)
        return go(request, f"/jobs/{job_id}#preview")
    elif action == "retry":
        feedback = str(form.get("feedback", "")).strip()[:10_000]
        await records.job_retry(job_id, feedback or None)
    elif action == "cancel":
        await records.job_cancel(job_id)
    elif action == "accept":
        await records.job_accept(job_id, session.admin_name)
    elif action == "dismiss":
        await records.job_cancel(job_id)
    elif action == "turn-into-job":
        title = str(form.get("title", "")).strip()
        goal = str(form.get("goal", "")).strip()
        context = str(form.get("context", "")).strip()
        done = str(form.get("done_criteria", "")).strip()
        if not 1 <= len(title) <= 200 or not 1 <= len(goal) <= 20_000 or len(context) > 50_000 or len(done) > 10_000:
            return Response("Title, goal, context or done criteria is too long or empty", status_code=400)
        capability = str(form.get("capability") or "research")
        if capability not in CAPABILITIES:
            return Response("Unknown capability", status_code=400)
        new_id = await records.idea_convert(job_id, session.admin_name, job["project_id"], title, goal, context, done,
                                            capability)
        if new_id is None:
            return Response("Idea is no longer in review", status_code=400)
        return go(request, local_next(request, form.get("next")) or f"/jobs/{new_id}")
    else:
        return Response("Not found", status_code=404)
    back = local_next(request, form.get("next"))
    return go(request, back or f"/jobs/{job_id}")


@router.get("/jobs/{job_id}/preview", response_class=HTMLResponse)
async def job_preview(request: Request, job_id: int) -> Response:
    """The preview block, polled while a build waits or runs."""
    session = await admin(request)
    records = request.app.state.records
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    return render(request, "partials/preview.html", session, job=job, preview=await records.preview_get(job_id),
                  project=await records.project_get(job["project_id"]), diff=await records.job_diff_get(job_id))


@router.get("/jobs/{job_id}/preview/view", response_class=HTMLResponse)
async def job_preview_view(request: Request, job_id: int) -> Response:
    """Show a ready preview inside the signed-in city page."""
    session = await admin(request)
    job = await _job(request, job_id)
    if job is None:
        return Response("Not found", status_code=404)
    preview = await request.app.state.records.preview_get(job_id)
    if not preview or preview.get("status") != "ready":
        return Response("Not found", status_code=404)
    return render(request, "job_preview.html", session, job=job, preview_url=preview_url(request, job_id))
