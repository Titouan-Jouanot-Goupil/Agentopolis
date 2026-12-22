"""Projects: clone a repository from its URL or start empty, start, pause,
archive, delete; the git work itself runs in the dispatcher's containers."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

import re

from city.projects import credentials
from city.projects.credentials import CredentialError
from city.projects.urls import UrlError, check_name, parse_git_url
from city.web import citymap
from city.web.pages import admin, checked_form, go, render
from city.web.i18n import tr
from city.web.needs import CREDENTIAL_CHECKS_KEY, credential_refusals, repair_steps

router = APIRouter()

CAPABILITIES = ("code", "cheap", "research", "long_context", "hard")
OUTPUT_RE = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._/-]{0,199}")
IDEA_FOCUSES = ("new", "improve", "both")


def validate_idea_settings(time: str, focus: str, topics: str = "", ideas_per_day: str | int = 1) -> list[str]:
    """Validate daily idea preferences and return normalized non-empty topics."""
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time):
        raise ValueError("time must be a valid HH:MM time (UTC)")
    if focus not in IDEA_FOCUSES:
        raise ValueError("focus must be new, improve, or both")
    if not re.fullmatch(r"[1-5]", str(ideas_per_day)):
        raise ValueError("ideas per day must be between 1 and 5")
    normalized_topics = [line.strip() for line in topics.splitlines() if line.strip()]
    if len(normalized_topics) > 10:
        raise ValueError("enter no more than 10 topics")
    if any(len(topic) > 200 for topic in normalized_topics):
        raise ValueError("each topic must be at most 200 characters")
    return normalized_topics


def _records(request: Request):
    return request.app.state.records


def _credentials(request: Request) -> list[dict]:
    return [c for c in credentials.list_all(request.app.state.settings.git_credentials_dir)
            if c["kind"] in credentials.KINDS]


def _credential_for(request: Request, form, url) -> str | None:
    """The saved credential picked in the form, checked against the URL; None for none."""
    name = str(form.get("credential", "") or "").strip()
    if not name:
        return None
    if url is None:
        raise CredentialError("an empty project needs no credential")
    credentials.check_fits(request.app.state.settings.git_credentials_dir, name, url.scheme, url.host)
    return name


async def _projects_page(request: Request, session, *, error: str | None = None, form: dict | None = None,
                         status: int = 200) -> HTMLResponse:
    projects = await _records(request).project_list()
    return render(request, "projects.html", session, status=status, projects=projects, error=error,
                  form=form or {}, hosts=request.app.state.settings.git_hosts, credentials=_credentials(request))


@router.get("/projects", response_class=HTMLResponse)
async def projects(request: Request) -> Response:
    session = await admin(request)
    return await _projects_page(request, session)


@router.post("/projects/check", response_class=HTMLResponse)
async def project_check(request: Request) -> Response:
    """Ask the dispatcher for git ls-remote; the answer is polled with htmx."""
    session = await admin(request)
    form = await checked_form(request, session)
    try:
        url = parse_git_url(str(form.get("url", "")), request.app.state.settings.git_hosts)
        credential = _credential_for(request, form, url)
    except (UrlError, CredentialError) as exc:
        return render(request, "partials/task.html", session, task=None, error=str(exc))
    task_id = await _records(request).task_create("check", {"url": url.url, "credential": credential})
    task = await _records(request).task_get(task_id)
    return render(request, "partials/task.html", session, task=task, suggested=url.suggested_name)


@router.get("/tasks/{task_id}", response_class=HTMLResponse)
async def task_status(request: Request, task_id: int) -> Response:
    session = await admin(request)
    task = await _records(request).task_get(task_id)
    if task is None:
        return Response("Not found", status_code=404)
    return render(request, "partials/task.html", session, task=task)


@router.post("/projects")
async def project_create(request: Request) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    settings = request.app.state.settings
    records = _records(request)
    raw_url = str(form.get("url", "")).strip()
    values = {"url": raw_url, "name": str(form.get("name", "")).strip(),
              "credential": str(form.get("credential", "") or "").strip()}
    try:
        url = parse_git_url(raw_url, settings.git_hosts) if raw_url else None
        name = check_name(values["name"] or (url.suggested_name if url else ""))
        credential = _credential_for(request, form, url)
    except (UrlError, CredentialError) as exc:
        return await _projects_page(request, session, error=str(exc), form=values, status=400)
    project_id = await records.project_create(name, f"{settings.projects_dir}/{name}", url.url if url else None,
                                              credential=credential)
    if project_id is None:
        return await _projects_page(request, session, error=tr("a project named {name} already exists", name=name),
                                    form=values, status=409)
    if url:
        await records.task_create("clone", {}, project_id)
    else:
        await records.task_create("init", {"branch": "main"}, project_id)
    return go(request, f"/projects/{project_id}")


@router.get("/projects/{project_id}", response_class=HTMLResponse)
async def project_page(request: Request, project_id: int) -> Response:
    session = await admin(request)
    records = _records(request)
    project = await records.project_get(project_id)
    if project is None:
        return Response("Not found", status_code=404)
    jobs = await records.job_list(project_id=project_id)
    task = await records.task_latest(project_id)
    suggested = {}
    if task and task["kind"] == "clone" and isinstance(task.get("result"), dict):
        suggested = task["result"].get("preview") or {}
    refused = (await credential_refusals(records, [project])).get(project_id)
    checks = await records.state_get(CREDENTIAL_CHECKS_KEY) or {}
    return render(request, "project.html", session, project=project, jobs=jobs, task=task,
                  credential_refused=refused, credential_steps=repair_steps(refused.get("kind")) if refused else "",
                  credential_checked=checks.get(str(project_id)),
                  capabilities=CAPABILITIES, error=request.query_params.get("error"),
                  graph=citymap.task_graph(await records.job_graph(project_id)), suggested=suggested,
                  credentials=_credentials(request), pushes=await records.tasks_recent(project_id, "push", 5))


@router.get("/projects/{project_id}/repo", response_class=HTMLResponse)
async def project_repo(request: Request, project_id: int) -> Response:
    """The repository block, polled while a clone runs."""
    session = await admin(request)
    records = _records(request)
    project = await records.project_get(project_id)
    if project is None:
        return Response("Not found", status_code=404)
    task = await records.task_latest(project_id)
    resp = render(request, "partials/repo.html", session, project=project, task=task)
    if project["repo_state"] != "pending" and request.headers.get("hx-request"):
        resp.headers["HX-Refresh"] = "true"     # settled: reload once so Start appears
    return resp


@router.post("/projects/{project_id}/{action}")
async def project_action(request: Request, project_id: int, action: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    records = _records(request)
    project = await records.project_get(project_id)
    if project is None:
        return Response("Not found", status_code=404)
    here = f"/projects/{project_id}"

    def back(message: str) -> Response:
        return go(request, f"{here}?error={quote(message)}")

    if action == "approve":
        if not await records.project_approve(project_id):
            return back(tr("This project has no clone request waiting."))
    elif action == "reject":
        if project["status"] != "awaiting_approval":
            return back(tr("This project has no clone request waiting."))
        await records.project_delete(project_id)        # nothing was cloned: no folder to remove
        return go(request, "/projects")
    elif action == "start":
        if project["repo_state"] != "ready":
            return back(tr("The repository is not ready yet."))
        await records.project_set_status(project_id, "active")
    elif action == "pause":
        await records.project_set_status(project_id, "paused")
    elif action == "archive":
        await records.project_set_status(project_id, "archived")
    elif action == "unarchive":
        await records.project_set_status(project_id, "paused")
    elif action == "reclone":
        if project["repo_state"] != "failed":
            return go(request, here)
        await records.project_set_repo(project_id, "pending")
        await records.task_create("clone" if project["repo_url"] else "init", {"branch": "main"}, project_id)
    elif action == "delete":
        if str(form.get("confirm", "")).strip() != project["name"]:
            return back(tr("Type the project name to delete it."))
        if any(j["status"] == "claimed" for j in await records.job_list(project_id=project_id)):
            return back(tr("A job is running: pause the project and wait for it to finish."))
        await records.project_delete(project_id)
        await records.task_create("delete", {"name": project["name"]})
        return go(request, "/projects")
    elif action == "credential":
        if not project["repo_url"]:
            return back(tr("An empty project needs no credential."))
        try:
            url = parse_git_url(project["repo_url"], request.app.state.settings.git_hosts)
            await records.project_set_credential(project_id, _credential_for(request, form, url))
            # Chosen again after a repair, under the same name too: check it now, not tonight.
            checks = await records.state_get(CREDENTIAL_CHECKS_KEY) or {}
            await records.state_set(CREDENTIAL_CHECKS_KEY,
                                    {k: v for k, v in checks.items() if k not in ("at", str(project_id))})
        except (UrlError, CredentialError) as exc:
            return back(str(exc))
    elif action == "pull-requests":
        allow = str(form.get("allow", "")) == "on"
        if allow and not (project["repo_url"] and project.get("credential")):
            return back(tr("Pull requests need a remote repository and a saved credential that can write."))
        await records.project_set_pull_requests(project_id, allow)
        await records.event(None, None, "pull_requests", {"project": project["name"], "allowed": allow,
                                                          "by": session.admin_name})
    elif action == "ideas":
        enabled = str(form.get("enabled", "")) == "on"
        idea_time = str(form.get("time", ""))
        focus = str(form.get("focus", ""))
        raw_topics = str(form.get("topics", ""))
        ideas_per_day = str(form.get("ideas_per_day", "1"))
        try:
            topics = validate_idea_settings(idea_time, focus, raw_topics, ideas_per_day)
        except ValueError as exc:
            return back(str(exc))
        await records.project_set_ideas(project_id, enabled, idea_time, focus, topics, int(ideas_per_day))
    elif action == "jobs":
        return await _job_create(request, session, form, project)
    elif action == "preview":
        install = str(form.get("install_cmd", "")).strip()
        build = str(form.get("build_cmd", "")).strip()
        output = str(form.get("output_dir", "")).strip().strip("/") or "."
        if any(len(c) > 500 or "\n" in c or "\r" in c for c in (install, build)):
            return back(tr("Install and build commands are one line of at most 500 characters each."))
        if not OUTPUT_RE.fullmatch(output) or ".." in output.split("/"):
            return back(tr("The output folder is a path inside the repository, such as dist or public."))
        await records.project_preview_set(project_id, install, build, output)
    else:
        return Response("Not found", status_code=404)
    return go(request, here)


async def _job_create(request: Request, session, form, project: dict) -> Response:
    records = _records(request)
    title = str(form.get("title", "")).strip()
    goal = str(form.get("goal", "")).strip()
    context = str(form.get("context", "")).strip()
    done = str(form.get("done_criteria", "")).strip()
    capability = str(form.get("capability", "code"))
    problems = []
    if not 1 <= len(title) <= 200:
        problems.append(tr("a title of 1 to 200 characters"))
    if not 1 <= len(goal) <= 20_000:
        problems.append(tr("a goal of 1 to 20,000 characters"))
    if len(context) > 50_000 or len(done) > 10_000:
        problems.append(tr("a shorter context or done criteria"))
    if capability not in CAPABILITIES:
        problems.append(tr("a known capability"))
    try:
        priority = int(form.get("priority") or 0)
        if not -100 <= priority <= 100:
            raise ValueError
    except ValueError:
        problems.append(tr("a priority from -100 to 100"))
        priority = 0
    depends: list[int] = []
    raw_deps = str(form.get("depends_on", "")).replace(",", " ").split()
    project_jobs = {j["id"] for j in await records.job_list(project_id=project["id"], limit=10_000)}
    for d in raw_deps:
        if not d.isdigit() or int(d) not in project_jobs:
            problems.append(tr("dependencies that are jobs of this project ({d} is not)", d=d))
            break
        depends.append(int(d))
    if problems:
        msg = "The job needs " + "; ".join(problems) + "."
        return go(request, f"/projects/{project['id']}?error={quote(msg)}")
    job_id = await records.job_create(project["id"], title, goal, context, done, capability, depends, priority)
    return go(request, f"/jobs/{job_id}")
