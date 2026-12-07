"""The city MCP server: lets the planner (Claude Code in the planner container)
call the city's API. Standard library only, stdio transport.

Claude Code starts it as `python -m city.mcp` (see images/planner/managed-mcp.json).
Messages are newline-delimited JSON-RPC 2.0 on stdin/stdout; logs go to stderr.
It calls the web container's planner API with the token in
/run/secrets/planner_token, and reads HANDOFF.md files from /srv/city/projects.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "city", "title": "Agentopolis city", "version": "5"}
API = os.environ.get("CITY_API", "http://web:3032/city/api/planner").rstrip("/")
TOKEN_FILE = os.environ.get("CITY_PLANNER_TOKEN_FILE", "/run/secrets/planner_token")
PROJECTS = Path(os.environ.get("CITY_PROJECTS_DIR", "/srv/city/projects"))
MAX_TEXT = 60_000
PUSH_WAIT_SECONDS = int(os.environ.get("CITY_PUSH_WAIT_SECONDS", "600"))

INSTRUCTIONS = (
    "Tools of the Agentopolis city. Write small jobs with clear done criteria in batches (add_jobs), let the"
    " workers run them, then review: list_jobs(status='in_review'), get_report, and accept, retry with"
    " feedback, or split each one. Accept only what meets its done criteria; merge an accepted branch in"
    " <project>/repo yourself. get_report shows the city's build check (`build`) of each job; retry or file a"
    " fix job when it failed. When a goal is merged and builds, open_pull_request asks the city to push it and"
    " open a pull request (projects whose admin allows it). Facts about the owner come only from the owner: file"
    " a job with `questions` and make the jobs that need the answers depend on it. Never ask for paid workers or"
    " API keys."
)

JOB_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Short title, up to 200 characters."},
        "goal": {"type": "string", "description": "What the worker must achieve."},
        "context": {"type": "string", "description": "Files, facts and constraints the worker needs."},
        "done_criteria": {"type": "string", "description": "Checkable criteria; the job is done when all hold."},
        "capability": {"type": "string", "enum": ["code", "cheap", "research", "long_context", "hard"],
                       "description": "What kind of worker it needs (default code)."},
        "depends_on": {"type": "array", "items": {"type": ["integer", "string"]},
                       "description": "Job ids that must be accepted first, or \"#n\" for the n-th job of this batch."},
        "priority": {"type": "integer", "minimum": -100, "maximum": 100},
        "questions": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 30,
                      "description": "Questions for the site's owner instead of work: the job waits"
                                     " (waiting_input) until they answer on the website, then comes to review"
                                     " with their answers as its report. Jobs that depend on it get the answers"
                                     " in their prompt. Use it for every fact about the owner or their work."},
        "token_budget": {"type": "integer", "minimum": 1000, "maximum": 5000000,
                         "description": "Tokens one run may use: at 85% the worker stops and writes a handoff."
                                        " Only workers that count tokens as they go (Aider) apply it; every run"
                                        " also stops at 85% of its worker's time limit."},
    },
    "required": ["title", "goal", "done_criteria"],
}


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


TOOLS: list[dict] = [
    {"name": "list_projects", "description": "List the city's projects with their status and repository state.",
     "inputSchema": _obj({})},
    {"name": "create_project", "description": "Create an empty project (a new git repository, set up at once).",
     "inputSchema": _obj({"name": {"type": "string", "description": "Lowercase letters, digits and dashes."}},
                         ["name"])},
    {"name": "clone_repo",
     "description": "Ask to clone a repository into a new project. An admin must approve it on the website first.",
     "inputSchema": _obj({"url": {"type": "string", "description": "https URL on an allowed git host."},
                          "name": {"type": "string", "description": "Project name (default: from the URL)."}},
                         ["url"])},
    {"name": "pause_project", "description": "Pause a project (paused=true) or start it (paused=false).",
     "inputSchema": _obj({"project": {"type": "string"}, "paused": {"type": "boolean"}}, ["project", "paused"])},
    {"name": "add_jobs", "description": "Add a batch of jobs (1 to 50) to a project.",
     "inputSchema": _obj({"project": {"type": "string"},
                          "jobs": {"type": "array", "items": JOB_SCHEMA, "minItems": 1, "maxItems": 50}},
                         ["project", "jobs"])},
    {"name": "list_jobs", "description": "List jobs, newest first, optionally for one project or one status"
                                         " (ready, waiting_input, claimed, in_review, accepted, retry, split, failed,"
                                         " cancelled).",
     "inputSchema": _obj({"project": {"type": "string"}, "status": {"type": "string"},
                          "limit": {"type": "integer", "minimum": 1, "maximum": 500}})},
    {"name": "get_report", "description": "A job's goal, done criteria, report, branch, error and last log lines.",
     "inputSchema": _obj({"job_id": {"type": "integer"}}, ["job_id"])},
    {"name": "get_handoff", "description": "A job's HANDOFF.md, if a worker left one (it stopped early: a quota,"
                                           " its budget, or its worker was disabled).",
     "inputSchema": _obj({"job_id": {"type": "integer"}}, ["job_id"])},
    {"name": "accept", "description": "Accept a job in review: it met its done criteria. Jobs that depend on it can"
                                      " start. Merge its branch in <project>/repo yourself.",
     "inputSchema": _obj({"job_id": {"type": "integer"}}, ["job_id"])},
    {"name": "retry", "description": "Send a job back with feedback on what to change.",
     "inputSchema": _obj({"job_id": {"type": "integer"}, "feedback": {"type": "string"}}, ["job_id", "feedback"])},
    {"name": "split", "description": "Replace a job that is not running by smaller jobs; jobs waiting for it wait"
                                     " for all of them.",
     "inputSchema": _obj({"job_id": {"type": "integer"},
                          "jobs": {"type": "array", "items": JOB_SCHEMA, "minItems": 1, "maxItems": 50}},
                         ["job_id", "jobs"])},
    {"name": "list_workers", "description": "List the workers: state, cost class, capabilities, jobs running,"
                                            " quota reset time.",
     "inputSchema": _obj({})},
    {"name": "build_job", "description": "Build a job's branch again (its preview, which is its build check). The"
                                         " city already builds each job with commits when it reaches review;"
                                         " get_report shows the result in `build`.",
     "inputSchema": _obj({"job_id": {"type": "integer"}}, ["job_id"])},
    {"name": "open_pull_request",
     "description": "Ask the city to push a branch of <project>/repo (default: its default branch, with your merges)"
                    " to agentopolis/<branch> on the project's remote and open a pull request (GitLab: merge"
                    " request) into the default branch. The city builds it first when the project has a build"
                    " command, and pushes nothing that fails. Never forced. Only for projects whose admin allows pull"
                    " requests (list_projects: pull_requests). Waits for the result, up to 10 minutes.",
     "inputSchema": _obj({"project": {"type": "string"},
                          "title": {"type": "string", "description": "The pull request's title (200 characters)."},
                          "description": {"type": "string", "description": "What it changes and how it was"
                                                                           " checked (markdown)."},
                          "branch": {"type": "string", "description": "Remote branch name, put under agentopolis/"
                                                                      " (default: from the title). Reuse it to add"
                                                                      " commits to an open pull request."},
                          "source": {"type": "string", "description": "Local branch to push (default: the default"
                                                                      " branch)."}},
                         ["project", "title"])},
    {"name": "get_task", "description": "A git task's state (a push: its build log, the pull request link).",
     "inputSchema": _obj({"task_id": {"type": "integer"}}, ["task_id"])},
    {"name": "list_reviews", "description": "The last automatic reviews (headless planner runs the city starts when"
                                            " jobs reach review): status, jobs, summary.",
     "inputSchema": _obj({"limit": {"type": "integer", "minimum": 1, "maximum": 50}})},
]


class ToolError(Exception):
    pass


def _token() -> str:
    try:
        return Path(TOKEN_FILE).read_text().strip()
    except OSError as exc:
        raise ToolError(f"cannot read the planner token ({TOKEN_FILE}): {exc.strerror}") from None


def api(method: str, path: str, body: dict | None = None, query: dict | None = None) -> Any:
    url = API + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {_token()}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read() or b"{}").get("error") or exc.reason
        except ValueError:
            message = exc.reason
        raise ToolError(f"{message} (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ToolError(f"the city's API does not answer ({API}): {exc}") from None


def _job_id(args: dict) -> int:
    value = args.get("job_id")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ToolError("job_id must be a positive whole number")
    return value


def _name(args: dict, key: str = "project") -> str:
    value = str(args.get(key) or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", value):
        raise ToolError(f"{key} must be a project name (lowercase letters, digits and dashes)")
    return value


def get_handoff(args: dict) -> Any:
    job_id = _job_id(args)
    job = api("GET", f"/jobs/{job_id}")
    name = _name({"project": job.get("project")})
    path = PROJECTS / name / "logs" / str(job_id) / "HANDOFF.md"
    try:
        text = path.read_text(errors="replace")
    except FileNotFoundError:
        return {"job_id": job_id, "handoff": None, "note": "no HANDOFF.md yet"}
    except OSError as exc:
        raise ToolError(f"cannot read {path}: {exc.strerror}") from None
    return {"job_id": job_id, "path": str(path), "handoff": text[-MAX_TEXT:]}


def _task_id(args: dict) -> int:
    value = args.get("task_id")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ToolError("task_id must be a positive whole number")
    return value


def open_pull_request(args: dict, wait: float | None = None, sleep=time.sleep) -> Any:
    body = {k: args.get(k) for k in ("title", "description", "branch", "source") if args.get(k)}
    made = api("POST", f"/projects/{_name(args)}/pull-requests", body)
    tid = made["task_id"]
    deadline = time.monotonic() + (PUSH_WAIT_SECONDS if wait is None else wait)
    while True:
        task = api("GET", f"/tasks/{tid}")
        if task.get("status") in ("done", "failed"):
            return task
        if time.monotonic() >= deadline:
            return {**task, "note": f"still {task.get('status')}: check later with get_task(task_id={tid})"}
        sleep(5)


HANDLERS: dict[str, Callable[[dict], Any]] = {
    "list_projects": lambda a: api("GET", "/projects"),
    "create_project": lambda a: api("POST", "/projects", {"name": _name(a, "name")}),
    "clone_repo": lambda a: api("POST", "/projects", {"url": str(a.get("url") or ""), "name": a.get("name")}),
    "pause_project": lambda a: api("POST", f"/projects/{_name(a)}/pause", {"paused": a.get("paused") is not False}),
    "add_jobs": lambda a: api("POST", "/jobs", {"project": _name(a), "jobs": a.get("jobs")}),
    "list_jobs": lambda a: api("GET", "/jobs", query={"project": a.get("project") and _name(a),
                                                       "status": a.get("status"), "limit": a.get("limit")}),
    "get_report": lambda a: api("GET", f"/jobs/{_job_id(a)}"),
    "get_handoff": get_handoff,
    "accept": lambda a: api("POST", f"/jobs/{_job_id(a)}/accept", {}),
    "retry": lambda a: api("POST", f"/jobs/{_job_id(a)}/retry", {"feedback": str(a.get("feedback") or "")}),
    "split": lambda a: api("POST", f"/jobs/{_job_id(a)}/split", {"jobs": a.get("jobs")}),
    "list_workers": lambda a: api("GET", "/workers"),
    "build_job": lambda a: api("POST", f"/jobs/{_job_id(a)}/build", {}),
    "open_pull_request": open_pull_request,
    "get_task": lambda a: api("GET", f"/tasks/{_task_id(a)}"),
    "list_reviews": lambda a: api("GET", "/reviews", query={"limit": a.get("limit")}),
}
assert set(HANDLERS) == {t["name"] for t in TOOLS}


def call_tool(name: str, args: Any) -> dict:
    handler = HANDLERS.get(name)
    if handler is None:
        raise KeyError(name)
    if not isinstance(args, dict):
        args = {}
    try:
        result = handler(args)
    except ToolError as exc:
        return {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
    text = json.dumps(result, indent=1, ensure_ascii=False, default=str)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n… (cut: ask for fewer items)"
    return {"content": [{"type": "text", "text": text}], "isError": False}


def handle(msg: Any) -> dict | None:
    """One JSON-RPC message in, the response out (None for notifications)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32600, "message": "invalid request"}}
    method, mid, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:
        return None                     # notifications/initialized, notifications/cancelled, ...

    def ok(result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        asked = params.get("protocolVersion") if isinstance(params, dict) else None
        return ok({"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name") if isinstance(params, dict) else None
        try:
            return ok(call_tool(str(name), params.get("arguments")))
        except KeyError:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def serve(stdin=sys.stdin, stdout=sys.stdout) -> None:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            if isinstance(msg, list):       # batches (older protocol versions)
                out = [r for r in (handle(m) for m in msg) if r is not None] or None
            else:
                out = handle(msg)
        if out is not None:
            stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            stdout.flush()
