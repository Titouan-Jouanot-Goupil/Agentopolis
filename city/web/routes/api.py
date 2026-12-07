"""The planner's API: what the city MCP server in the planner container calls.

Every route needs `Authorization: Bearer <planner_token>` (the secret file
/run/secrets/planner_token, shared with the planner container only). No cookie
is involved, so there is no CSRF token either.

The planner can create projects (a clone waits for an admin's approval), add,
list, accept, retry and split jobs, read reports, list workers and pause or
start a project. It cannot touch worker files, settings or the Paid lock.

0.9.6: it can ask for a job's build check, and ask the city to push a branch and
open a pull request on a project whose admin turned pull requests on (the city
pushes with the project's saved credential: the planner never holds it). It can
read the automatic reviews' summaries.
"""

from __future__ import annotations

import hmac
import json
import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from city.config import ConfigError
from city.projects.urls import UrlError, check_name, parse_git_url
from city.web.routes.projects import CAPABILITIES

router = APIRouter(prefix="/api/planner")

MAX_BATCH = 50
MAX_DEPENDS = 20
WHO = "planner"


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def error_response(exc: ApiError) -> JSONResponse:
    return JSONResponse({"error": exc.message}, status_code=exc.status)


def _expected_token(request: Request) -> str | None:
    state = request.app.state
    if getattr(state, "planner_token", None) is None:
        try:
            state.planner_token = request.app.state.settings.secret("planner_token")
        except ConfigError:
            return None
    return state.planner_token


async def planner_only(request: Request) -> None:
    expected = _expected_token(request)
    if not expected:
        raise ApiError(503, "the planner token is not set up: run ops/make-secrets.sh and restart web")
    got = request.headers.get("authorization", "")
    if not got.startswith("Bearer ") or not hmac.compare_digest(got[7:].strip().encode(), expected.encode()):
        raise ApiError(401, "a valid planner token is required")


def _records(request: Request):
    return request.app.state.records


async def _body(request: Request) -> dict:
    try:
        data = json.loads(await request.body() or b"{}")
    except ValueError:
        raise ApiError(400, "the body must be JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "the body must be a JSON object")
    return data


async def _project(request: Request, name: Any) -> dict:
    project = await _records(request).project_by_name(str(name or ""))
    if project is None:
        raise ApiError(404, f"no project named {name!r}: list_projects shows them")
    return project


async def _job(request: Request, job_id: int) -> dict:
    job = await _records(request).job_get(job_id)
    if job is None:
        raise ApiError(404, f"no job {job_id}")
    return job


def _text(value: Any, field: str, low: int, high: int, problems: list[str], where: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not low <= len(text) <= high:
        problems.append(f"{where}: {field} must be {low} to {high} characters")
    return text


MAX_QUESTIONS = 30          # a job with questions waits for the admin's answers (status waiting_input)


def check_jobs(raw: Any, existing: set[int]) -> tuple[list[dict], list[str]]:
    """Validate a batch of job specs. depends_on holds ids of this project's jobs
    (`existing`) or "#n" for the n-th job of this batch (an earlier one)."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_BATCH:
        return [], [f"jobs must be a list of 1 to {MAX_BATCH} jobs"]
    jobs, problems = [], []
    for i, spec in enumerate(raw, 1):
        where = f"job {i}"
        if not isinstance(spec, dict):
            problems.append(f"{where}: must be an object")
            continue
        job = {
            "title": _text(spec.get("title"), "title", 1, 200, problems, where),
            "goal": _text(spec.get("goal"), "goal", 1, 20_000, problems, where),
            "context": _text(spec.get("context", ""), "context", 0, 50_000, problems, where),
            "done_criteria": _text(spec.get("done_criteria"), "done_criteria", 1, 10_000, problems, where),
            "capability": spec.get("capability") or "code",
            "priority": spec.get("priority", 0),
            "token_budget": spec.get("token_budget"),
        }
        if job["capability"] not in CAPABILITIES:
            problems.append(f"{where}: capability must be one of {', '.join(CAPABILITIES)}")
        if not isinstance(job["priority"], int) or isinstance(job["priority"], bool) or not -100 <= job["priority"] <= 100:
            problems.append(f"{where}: priority must be a whole number from -100 to 100")
        budget = job["token_budget"]
        if budget is not None and (not isinstance(budget, int) or isinstance(budget, bool)
                                   or not 1_000 <= budget <= 5_000_000):
            problems.append(f"{where}: token_budget must be a whole number from 1000 to 5000000")
        deps = spec.get("depends_on") or []
        if not isinstance(deps, list) or len(deps) > MAX_DEPENDS:
            problems.append(f"{where}: depends_on must be a list of at most {MAX_DEPENDS} items")
            deps = []
        checked: list[int | str] = []
        for d in deps:
            if isinstance(d, int) and not isinstance(d, bool) and d in existing:
                checked.append(d)
            elif isinstance(d, str) and d.startswith("#") and d[1:].isdigit() and 1 <= int(d[1:]) < i:
                checked.append(f"#{int(d[1:])}")
            else:
                problems.append(f"{where}: depends_on {d!r} is neither a job of this project nor an earlier"
                                f" job of this batch (\"#1\" to \"#{i - 1}\")" if i > 1 else
                                f"{where}: depends_on {d!r} is not a job of this project")
        job["depends_on"] = checked
        questions = spec.get("questions")
        if questions is not None:
            if (not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS
                    or not all(isinstance(q, str) and 1 <= len(q.strip()) <= 1000 for q in questions)):
                problems.append(f"{where}: questions must be a list of 1 to {MAX_QUESTIONS} questions"
                                " of 1 to 1000 characters")
            else:
                job["questions"] = [q.strip() for q in questions]
        jobs.append(job)
    return jobs, problems


def job_summary(j: dict) -> dict:
    return {"id": j["id"], "project": j.get("project_name"), "title": j["title"], "status": j["status"],
            "capability": j["capability"], "depends_on": list(j.get("depends_on") or []),
            "worker": j.get("worker_slug"), "attempts": j.get("attempts"), "parent_id": j.get("parent_id"),
            "pause_reason": j.get("pause_reason"), "last_error": j.get("last_error"),
            "build": j.get("build_status"),
            "updated_at": j["updated_at"].isoformat() if j.get("updated_at") else None}


def has_build(project: dict) -> bool:
    return project.get("output_dir") is not None and bool(
        (project.get("build_cmd") or "").strip() or (project.get("install_cmd") or "").strip())


@router.get("/projects", dependencies=[Depends(planner_only)])
async def list_projects(request: Request) -> JSONResponse:
    projects = await _records(request).project_list(include_archived=False)
    keys = ("id", "name", "status", "repo_state", "repo_url", "default_branch", "path", "requested_by",
            "allow_pull_requests", "install_cmd", "build_cmd")
    out = []
    for p in projects:
        item = {k: p.get(k) for k in keys}
        item["build_check"] = has_build(p)
        item["pull_requests"] = bool(p.get("allow_pull_requests") and p.get("repo_url") and p.get("credential"))
        out.append(item)
    return JSONResponse({"projects": out})


@router.post("/projects", dependencies=[Depends(planner_only)])
async def create_project(request: Request) -> JSONResponse:
    """With url: a clone request an admin must approve. Without: an empty repository, set up at once."""
    data = await _body(request)
    settings = request.app.state.settings
    raw_url = str(data.get("url") or "").strip()
    try:
        url = parse_git_url(raw_url, settings.git_hosts) if raw_url else None
        name = check_name(str(data.get("name") or "").strip() or (url.suggested_name if url else ""))
    except UrlError as exc:
        raise ApiError(400, str(exc)) from None
    records = _records(request)
    status = "awaiting_approval" if url else "paused"
    project_id = await records.project_create(name, f"{settings.projects_dir}/{name}", url.url if url else None,
                                              status=status, requested_by=WHO)
    if project_id is None:
        raise ApiError(409, f"a project named {name} already exists")
    if url:
        note = ("Clone requested. An admin must approve it on the Projects page; then it is cloned and stays"
                " paused until started (pause_project with paused=false).")
    else:
        await records.task_create("init", {"branch": "main"}, project_id)
        note = "Empty repository being set up. Start it with pause_project(paused=false) once its repo is ready."
    await records.event(None, None, "planner_project", {"project": name, "clone": bool(url)})
    return JSONResponse({"id": project_id, "name": name, "status": status, "note": note}, status_code=201)


@router.post("/projects/{name}/pause", dependencies=[Depends(planner_only)])
async def pause_project(request: Request, name: str) -> JSONResponse:
    data = await _body(request)
    project = await _project(request, name)
    records = _records(request)
    if data.get("paused", True) is not False:
        if project["status"] == "active":
            await records.project_set_status(project["id"], "paused")
        return JSONResponse({"name": name, "status": "paused" if project["status"] == "active" else project["status"]})
    if project["status"] == "awaiting_approval":
        raise ApiError(409, "the clone still waits for an admin's approval on the Projects page")
    if project["status"] == "archived":
        raise ApiError(409, "the project is archived: only an admin can bring it back")
    if project["repo_state"] != "ready":
        raise ApiError(409, f"the repository is not ready yet (repo_state {project['repo_state']})")
    await records.project_set_status(project["id"], "active")
    return JSONResponse({"name": name, "status": "active"})


@router.get("/jobs", dependencies=[Depends(planner_only)])
async def list_jobs(request: Request, project: str | None = None, status: str | None = None,
                    limit: int = 100) -> JSONResponse:
    project_id = (await _project(request, project))["id"] if project else None
    jobs = await _records(request).job_list(project_id=project_id, status=status or None,
                                            limit=max(1, min(int(limit), 500)))
    return JSONResponse({"jobs": [job_summary(j) for j in jobs]})


@router.post("/jobs", dependencies=[Depends(planner_only)])
async def add_jobs(request: Request) -> JSONResponse:
    data = await _body(request)
    project = await _project(request, data.get("project"))
    if project["status"] == "archived":
        raise ApiError(409, "the project is archived")
    records = _records(request)
    existing = {j["id"] for j in await records.job_list(project_id=project["id"], limit=10_000)}
    jobs, problems = check_jobs(data.get("jobs"), existing)
    if problems:
        raise ApiError(400, "; ".join(problems[:20]))
    ids = await records.jobs_create(project["id"], jobs)
    note = None if project["status"] == "active" else (
        f"project {project['name']} is {project['status']}: the jobs wait until it is active")
    return JSONResponse({"ids": ids, "note": note}, status_code=201)


@router.get("/jobs/{job_id}", dependencies=[Depends(planner_only)])
async def get_job(request: Request, job_id: int) -> JSONResponse:
    j = await _job(request, job_id)
    out = job_summary(j)
    out.update({k: j.get(k) for k in ("goal", "context", "done_criteria", "branch", "base_commit",
                                      "planner_feedback", "handoff_count", "token_budget", "report",
                                      "questions")})
    out["log_tail"] = "\n".join((j.get("log_tail") or "").splitlines()[-30:])
    out["project_path"] = j.get("project_path")
    if j.get("build_status"):
        p = await _records(request).preview_get(job_id) or {}
        out["build"] = {"status": j["build_status"], "commit": (j.get("build_head") or "")[:12] or None,
                        "error": j.get("build_error"), "requested_by": j.get("build_requested_by"),
                        "log_tail": "\n".join((p.get("log") or "").splitlines()[-40:])}
    return JSONResponse(out)


@router.post("/jobs/{job_id}/build", dependencies=[Depends(planner_only)])
async def build_job(request: Request, job_id: int) -> JSONResponse:
    """Build the job's branch (its preview): the result shows in get_report's `build`."""
    j = await _job(request, job_id)
    records = _records(request)
    project = await records.project_get(j["project_id"])
    if not has_build(project):
        raise ApiError(409, f"project {project['name']} has no build settings: an admin sets the install and build"
                            " commands on its page")
    if not j.get("branch"):
        raise ApiError(409, f"job {job_id} has no branch yet")
    if not await records.preview_request(job_id, WHO):
        raise ApiError(409, f"job {job_id}'s build is already waiting or running")
    return JSONResponse({"id": job_id, "build": "pending", "note": "get_report shows the result when it is done"},
                        status_code=202)


@router.post("/jobs/{job_id}/accept", dependencies=[Depends(planner_only)])
async def accept_job(request: Request, job_id: int) -> JSONResponse:
    j = await _job(request, job_id)
    if not await _records(request).job_accept(job_id, WHO):
        raise ApiError(409, f"job {job_id} is {j['status']}: only a job in_review can be accepted")
    return JSONResponse({"id": job_id, "status": "accepted", "branch": j.get("branch")})


@router.post("/jobs/{job_id}/retry", dependencies=[Depends(planner_only)])
async def retry_job(request: Request, job_id: int) -> JSONResponse:
    data = await _body(request)
    feedback = str(data.get("feedback") or "").strip()
    if not 1 <= len(feedback) <= 10_000:
        raise ApiError(400, "feedback must be 1 to 10000 characters: say what to change")
    j = await _job(request, job_id)
    if not await _records(request).job_retry(job_id, feedback):
        raise ApiError(409, f"job {job_id} is {j['status']}: only in_review, failed or cancelled jobs can be retried")
    return JSONResponse({"id": job_id, "status": "retry"})


@router.post("/jobs/{job_id}/split", dependencies=[Depends(planner_only)])
async def split_job(request: Request, job_id: int) -> JSONResponse:
    data = await _body(request)
    j = await _job(request, job_id)
    records = _records(request)
    existing = {x["id"] for x in await records.job_list(project_id=j["project_id"], limit=10_000)} - {job_id}
    jobs, problems = check_jobs(data.get("jobs"), existing)
    if problems:
        raise ApiError(400, "; ".join(problems[:20]))
    ids = await records.job_split(job_id, jobs, WHO)
    if ids is None:
        raise ApiError(409, f"job {job_id} is {j['status']}: a running, accepted or already split job cannot be split")
    return JSONResponse({"id": job_id, "status": "split", "into": ids}, status_code=201)


PR_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,150}$")


@router.post("/projects/{name}/pull-requests", dependencies=[Depends(planner_only)])
async def open_pull_request(request: Request, name: str) -> JSONResponse:
    """Ask the city to build a branch of <project>/repo, push it to agentopolis/<branch> on
    the remote and open a pull request into the default branch."""
    data = await _body(request)
    project = await _project(request, name)
    records = _records(request)
    if not project.get("allow_pull_requests"):
        raise ApiError(403, f"pull requests are off for {name}: an admin turns them on on the project's page")
    if not project.get("repo_url"):
        raise ApiError(409, f"{name} has no remote repository")
    if not project.get("credential"):
        raise ApiError(409, f"{name} has no saved git credential: an admin picks one that can write")
    title = " ".join(str(data.get("title") or "").split())
    description = str(data.get("description") or "").strip()
    source = str(data.get("source") or project.get("default_branch") or "main").strip()
    branch = str(data.get("branch") or "").strip().strip("/")
    if not 1 <= len(title) <= 200:
        raise ApiError(400, "title must be 1 to 200 characters")
    if len(description) > 20_000:
        raise ApiError(400, "description must be at most 20000 characters")
    for label, value in (("source", source), ("branch", branch)):
        if label == "branch" and not value:
            continue
        if not PR_BRANCH_RE.match(value) or ".." in value or value.startswith("-") or value.endswith(".lock"):
            raise ApiError(400, f"{label} is not a valid branch name")
    if not branch:
        branch = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "changes"
    if branch.removeprefix("agentopolis/") == (project.get("default_branch") or "main"):
        raise ApiError(400, "the pull request needs a branch of its own, not the default branch")
    if await records.task_open(project["id"], "push"):
        raise ApiError(409, f"a push of {name} is already waiting or running: get_task shows it")
    tid = await records.task_create("push", {"source": source, "branch": branch, "title": title,
                                             "description": description, "requested_by": WHO}, project["id"])
    await records.event(None, None, "planner_push", {"project": name, "task": tid, "source": source})
    return JSONResponse({"task_id": tid, "status": "pending", "branch": "agentopolis/" + branch.removeprefix("agentopolis/"),
                         "note": "the city builds the branch first when the project has a build command"},
                        status_code=202)


@router.get("/tasks/{task_id}", dependencies=[Depends(planner_only)])
async def get_task(request: Request, task_id: int) -> JSONResponse:
    t = await _records(request).task_get(task_id)
    if t is None:
        raise ApiError(404, f"no task {task_id}")
    return JSONResponse({"id": t["id"], "kind": t["kind"], "status": t["status"], "error": t.get("error"),
                         "result": t.get("result"), "output_tail": "\n".join((t.get("output") or "").splitlines()[-40:]),
                         "finished_at": t["finished_at"].isoformat() if t.get("finished_at") else None})


@router.get("/reviews", dependencies=[Depends(planner_only)])
async def list_reviews(request: Request, limit: int = 5) -> JSONResponse:
    runs = await _records(request).reviews_recent(max(1, min(int(limit), 50)))
    return JSONResponse({"reviews": [
        {"id": r["id"], "status": r["status"], "jobs": list(r["jobs"] or []), "summary": r["summary"],
         "error": r.get("error"), "started_at": r["started_at"].isoformat(),
         "sleep_until": r["sleep_until"].isoformat() if r.get("sleep_until") else None} for r in runs]})


@router.get("/workers", dependencies=[Depends(planner_only)])
async def list_workers(request: Request) -> JSONResponse:
    workers = await _records(request).workers_list(include_removed=False)
    keys = ("slug", "name", "adapter", "status", "cost_class", "capabilities", "running", "max_running",
            "last_error")
    out = []
    for w in workers:
        item = {k: w.get(k) for k in keys}
        item["resets_at"] = w["resets_at"].isoformat() if w.get("resets_at") else None
        out.append(item)
    return JSONResponse({"workers": out})
