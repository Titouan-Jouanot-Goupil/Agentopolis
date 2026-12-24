#!/usr/bin/env python3
"""Ship a city change the safe way (run by the planner, in its container).

    python3 ops/ship.py city-app [city-security ...]   test, sync the project, deploy these images
    python3 ops/ship.py --no-deploy                    test and sync only. The nightly self-deploy ships what
                                                       /srv/city/app lacks: for tonight, put it back to the
                                                       live commit after this (git reset --keep <live commit>)

Steps, stopping at the first failure:
1. /srv/city/app must be clean (everything committed).
2. The full suite in a plain clone (SUITE, refreshed to HEAD; Docker cannot see /tmp,
   and a git worktree breaks two git tests), inside the web image with PostgreSQL.
3. The city's own project (settings: city_self_project, default agentopolis-main) gets
   /srv/city/app's main, fast-forward only: the nightly self-deploy needs that ancestry.
4. Each image in turn: wait until no patch run, no security self-update helper and no
   unhealthy service; `city-security patch --now --force --image <image>`; then wait for
   the helper again (the security service replaces itself after its own run). Never
   `docker compose up --force-recreate` while a helper runs: the website went down that way.

city-planner restarts this container: give it last, alone, after telling the admin.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

APP = Path(os.environ.get("CITY_APP", "/srv/city/app"))
PROJECTS = Path(os.environ.get("CITY_PROJECTS", "/srv/city/projects"))
SELF_PROJECT = os.environ.get("CITY_SELF_PROJECT", "agentopolis-main")
SUITE = PROJECTS / SELF_PROJECT / "suite-0934"
UPLOAD_PACK = "--upload-pack=git -c safe.directory='*' upload-pack"
IMAGES = ("city-app", "city-security", "city-planner", "city-preview", "city-db",
          "city-worker-aider", "city-worker-codex", "city-worker-antigravity", "city-worker-copilot",
          "city-worker-kiro", "city-worker-grok", "city-worker-claude")
RESULT_RE = re.compile(r"patch run #(\d+): (\w+)")


def sh(cmd: list[str], cwd: Path | None = None, timeout: int = 3600) -> tuple[int, str]:
    out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return out.returncode, out.stdout + out.stderr


def say(line: str) -> None:
    print(f"ship: {line}", flush=True)


def suite_summary(output: str) -> str:
    """The pytest result line ("640 passed, 109 skipped in 80s"), or the last line."""
    lines = [line for line in output.splitlines() if line.strip()]
    found = [line for line in lines if re.search(r"\d+ (passed|failed)", line)]
    return (found or lines or ["no output"])[-1].strip("= ")


def patch_result(output: str) -> tuple[int | None, str]:
    """(run id, result) from `city-security patch` output; result "unknown" if none."""
    found = RESULT_RE.findall(output)
    return (int(found[-1][0]), found[-1][1]) if found else (None, "unknown")


def busy(ps_json: str, containers: str) -> str | None:
    """Why it is not safe to deploy now, from `docker compose ps --format json` and `docker ps` names."""
    if any(name.startswith("city-security-update") for name in containers.split()):
        return "the security service is replacing itself"
    for line in ps_json.splitlines():
        try:
            svc = json.loads(line)
        except ValueError:
            continue
        if svc.get("State") != "running":
            return f"service {svc.get('Service')} is {svc.get('State')}"
        if svc.get("Health") not in ("", "healthy", None):
            return f"service {svc.get('Service')} is {svc.get('Health')}"
    return None


def wait_quiet(limit: int = 1800) -> bool:
    start = time.monotonic()
    while time.monotonic() - start < limit:
        _, ps = sh(["docker", "compose", "ps", "--all", "--format", "json"], cwd=APP, timeout=60)
        _, names = sh(["docker", "ps", "--format", "{{.Names}}"], timeout=60)
        why = busy(ps, names)
        if not why:
            return True
        say(f"waiting: {why}")
        time.sleep(10)
    return False


def main(argv: list[str]) -> int:
    deploy = [a for a in argv if not a.startswith("--")]
    unknown = [a for a in deploy if a not in IMAGES]
    if unknown or (not deploy and "--no-deploy" not in argv):
        print(__doc__)
        return 2
    if "city-planner" in deploy and deploy[-1] != "city-planner":
        say("city-planner must be the last image (it restarts this container)")
        return 2
    code, out = sh(["git", "status", "--porcelain"], cwd=APP)
    if code or out.strip():
        say(f"/srv/city/app is not clean: commit first\n{out}")
        return 1
    _, head = sh(["git", "rev-parse", "--short", "HEAD"], cwd=APP)
    say(f"HEAD {head.strip()}: full suite")
    if not SUITE.exists():
        sh(["git", "clone", "-q", str(APP), str(SUITE)])
    for cmd in (["git", "fetch", "-q", UPLOAD_PACK, str(APP), "main"], ["git", "checkout", "-q", "--detach", "FETCH_HEAD"]):
        code, out = sh(cmd, cwd=SUITE)
        if code:
            say(f"suite clone: {out}")
            return 1
    code, out = sh(["docker", "compose", "run", "--rm", "--no-deps", "-T", "-v", f"{SUITE}:/src:ro", "-w", "/src",
                    "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "CITY_REQUIRE_PG=1", "web", "python", "-m", "pytest", "-p",
                    "no:cacheprovider"], cwd=APP)
    say(f"suite: {suite_summary(out)}")
    if code:
        print("\n".join(out.splitlines()[-40:]))
        return 1
    repo = PROJECTS / SELF_PROJECT / "repo"
    for cmd in (["git", "fetch", "-q", UPLOAD_PACK, str(APP), "main:city-main-now", "-f"],
                ["git", "merge", "-q", "--ff-only", "city-main-now"]):
        code, out = sh(cmd, cwd=repo)
        if code:
            say(f"{SELF_PROJECT} main cannot take /srv/city/app's main by fast-forward: merge by hand\n{out}")
            return 1
    say(f"{SELF_PROJECT} main = {head.strip()}")
    for image in deploy:
        if not wait_quiet():
            say("the city did not settle in 30 minutes: stopped")
            return 1
        say(f"deploying {image}")
        code, out = sh(["docker", "compose", "exec", "-T", "security", "city-security", "patch", "--now", "--force",
                        "--image", image], cwd=APP)
        run_id, result = patch_result(out)
        say(f"{image}: patch run #{run_id}: {result}")
        if result != "ok":
            print("\n".join(out.splitlines()[-30:]))
            return 1
    if deploy and not wait_quiet():
        say("the city did not settle after the deploy")
        return 1
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
