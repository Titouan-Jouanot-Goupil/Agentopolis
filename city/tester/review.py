"""The weekly review of the city's code, by plain scripts (no model): the city
never changes its own repo, so it only reports.

On the committed tree (git archive HEAD of /srv/city/app, read-only here):
- every website route checks the session (or the planner's token), and every
  form that changes something checks its CSRF token;
- no shell command built from a string (shell=True, os.system, os.popen), no eval or exec;
- no secret in the code (Trivy's secret scanner).
The week's commits are listed in the run's summary.
"""

from __future__ import annotations

import ast
import asyncio
import io
import json
import os
import shutil
import tarfile
from pathlib import Path

from city.security.compose import APP, run as run_cmd
from city.tester.run import WORKDIR, TestRun

# Routes anyone may open, and POST routes that check their token another way.
PUBLIC = {"language.py:choose_language", "health.py:health", "health.py:city_health", "login.py:index", "login.py:login_get", "login.py:login_post", "login.py:logout",
          "guest.py:guest", "guest.py:guest_readme", "guest.py:guest_help"}  # fixed fictional demo (#26)
# preview_token_ok: a preview's files, by a link signed for a signed-in admin
# (sandboxed pages load them without the session cookie).
AUTH_CALLS = {"admin", "signed_in", "current_session", "_session", "preview_token_ok"}   # signed_in: the chat page only
AUTH_DEPENDENCIES = {"planner_only"}
CSRF_CALLS = {"checked_form", "session_token_valid"}
NO_CSRF_NEEDED = {"login.py:login_post"}         # PreSessionCsrf checks it
SHELL_FUNCS = {("os", "system"), ("os", "popen"), ("subprocess", "getoutput"), ("subprocess", "getstatusoutput")}


def git_env() -> dict:
    gitconfig = Path("/tmp/tester-review-gitconfig")
    gitconfig.write_text(f"[safe]\n\tdirectory = {APP}\n\tdirectory = {APP}/.git\n")
    return {"GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_OPTIONAL_LOCKS": "0"}


async def export_head(dest: Path) -> str:
    """The committed tree of /srv/city/app in dest (never the working tree)."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    _, sha = await run_cmd(["git", "-C", str(APP), "rev-parse", "HEAD"], timeout=30, env=git_env())
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(APP), "archive", "--format=tar", "HEAD", stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env={**os.environ, **git_env()})
    data, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError("git archive failed: " + err.decode()[-300:])
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")
    return sha.strip()


def decorator_routes(func: ast.AST) -> list[tuple[str, list[str]]]:
    """(HTTP method, dependency names) of each @router.<method>(...) decorator."""
    out = []
    for dec in getattr(func, "decorator_list", []):
        if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                and isinstance(dec.func.value, ast.Name) and dec.func.value.id == "router"):
            continue
        deps = []
        for kw in dec.keywords:
            if kw.arg == "dependencies":
                deps += [n.id for n in ast.walk(kw.value) if isinstance(n, ast.Name)]
        out.append((dec.func.attr, deps))
    return out


def called_names(func: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            f = node.func
            names.add(f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else "")
    return names


def route_problems(path: Path) -> list[tuple[str, str, str]]:
    """(key, severity, title) for each route of one routes module."""
    problems = []
    tree = ast.parse(path.read_text(), filename=str(path))
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        routes = decorator_routes(func)
        if not routes:
            continue
        name = f"{path.name}:{func.name}"
        calls = called_names(func)
        for method, deps in routes:
            authed = bool(calls & AUTH_CALLS) or bool(set(deps) & AUTH_DEPENDENCIES)
            if not authed and name not in PUBLIC:
                problems.append((f"route-auth:{name}", "high",
                                 f"Route {name} ({method.upper()}) checks no session or token"))
            if method in ("post", "put", "patch", "delete") and not set(deps) & AUTH_DEPENDENCIES \
                    and not calls & CSRF_CALLS and name not in NO_CSRF_NEEDED:
                problems.append((f"route-csrf:{name}", "high",
                                 f"Form route {name} ({method.upper()}) checks no CSRF token"))
    return problems


def shell_problems(path: Path, rel: str) -> list[tuple[str, str, str]]:
    problems = []
    try:
        tree = ast.parse(path.read_text(), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return problems
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        where = f"{rel}:{node.lineno}"
        if any(kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True
               for kw in node.keywords):
            problems.append((f"shell:{rel}", "medium", f"shell=True in {where}"))
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and (f.value.id, f.attr) in SHELL_FUNCS:
            problems.append((f"shell:{rel}", "medium", f"{f.value.id}.{f.attr}() in {where}"))
        if isinstance(f, ast.Name) and f.id in ("eval", "exec"):
            problems.append((f"eval:{rel}", "medium", f"{f.id}() in {where}"))
    return problems


async def secret_problems(root: Path) -> tuple[list[tuple[str, str, str]], str | None]:
    code, out = await run_cmd(["trivy", "fs", "--scanners", "secret", "--format", "json", "--quiet",
                               "--cache-dir", "/tmp/trivy-review", "--skip-dirs", "tests", str(root)],
                              timeout=600, keep=None)
    if code != 0:
        return [], out[-300:]
    try:
        data = json.loads(out[out.index("{"):])
    except ValueError:
        return [], "no JSON from trivy"
    problems = []
    for result in data.get("Results") or []:
        for s in result.get("Secrets") or []:
            target = result.get("Target", "")
            problems.append((f"secret:{target}:{s.get('RuleID')}", "critical",
                             f"Secret in the code: {s.get('Title')} in {target}:{s.get('StartLine')}"))
    return problems, None


async def review(svc, run: TestRun) -> None:
    root = WORKDIR / "review"
    sha = await export_head(root)
    run.summary["commit"] = sha[:12]
    code, out = await run_cmd(["git", "-C", str(APP), "log", "--since=7.days", "--format=%h %s"], timeout=30,
                              env=git_env())
    commits = [line for line in out.splitlines() if line.strip()] if code == 0 else []
    run.summary["week_commits"] = commits[:50]
    run.log(f"reviewing {sha[:12]}; {len(commits)} commit(s) this week")
    problems = []
    for path in sorted((root / "city" / "web" / "routes").glob("*.py")):
        problems += route_problems(path)
    for path in sorted((root / "city").rglob("*.py")):
        problems += shell_problems(path, str(path.relative_to(root)))
    for path in sorted((root / "ops").glob("*.py")):
        problems += shell_problems(path, str(path.relative_to(root)))
    found, err = await secret_problems(root)
    problems += found
    if err:
        run.log(f"secret scan failed: {err}")
        run.summary["secret_scan"] = "failed"
    else:
        run.log(f"secret scan (trivy): {len(found)} secret(s)")
        run.summary["secret_scan"] = "ok"
    for key, severity, title in problems:
        run.find(key, severity, title, f"commit {sha[:12]}")
    run.summary["checked"] = {"routes": len(list((root / "city" / "web" / "routes").glob("*.py"))),
                              "python_files": len(list((root / "city").rglob("*.py")))}
    shutil.rmtree(root, ignore_errors=True)
