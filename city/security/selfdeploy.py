"""Nightly self-deploy: bring the city's own project's merged work into /srv/city/app.

The city's code is also a city project (settings: city_self_project, e.g. "agentopolis-main").
Accepted jobs are merged into that project's default branch by the planner; each night the
security service fast-forwards /srv/city/app to that branch and runs a forced patch run of
every image. It never resets over local work, never forces, and never retries a commit
whose deploy failed: the next newer commit is tried the next night.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from city.security.compose import APP, run

STATE_KEY = "self_deploy"
UPLOAD_PACK = "git -c safe.directory=* upload-pack"
# The checkout belongs to another user than the security service: git refuses it as "dubious
# ownership" unless told to trust it (the source repository is read through UPLOAD_PACK).
GIT = ["git", "-c", "safe.directory=*"]


@dataclass
class DeployResult:
    applied: bool = False
    notice: str = ""
    previous: str = ""
    target: str = ""
    lines: list[str] = field(default_factory=list)


async def fast_forward(project_repo: Path, branch: str, state: dict | None, *, workdir: Path = APP,
                       paused: bool = False, patch_running: bool = False) -> DeployResult:
    """Fast-forward workdir to the project's branch when it is strictly ahead and clean."""
    result = DeployResult()
    note = result.lines.append
    state = state or {}
    if paused:
        note("self-deploy: the city is paused; skipped")
        return result
    if patch_running:
        note("self-deploy: a patch run is already running; skipped")
        return result
    code, out = await run([*GIT, "status", "--porcelain"], cwd=workdir, timeout=30)
    if code:
        result.notice = f"Self-deploy: git cannot read /srv/city/app: {out.strip()[-200:]}"
        note(result.notice)
        return result
    if out.strip():
        result.notice = "Self-deploy: /srv/city/app has uncommitted changes; deploy by hand"
        note(result.notice)
        return result
    code, head = await run([*GIT, "rev-parse", "HEAD"], cwd=workdir, timeout=30)
    result.previous = head.strip()
    code, out = await run([*GIT, "fetch", "--no-tags", f"--upload-pack={UPLOAD_PACK}", str(project_repo), branch],
                          cwd=workdir, timeout=300)
    if code:
        result.notice = f"Self-deploy: could not read {project_repo} ({branch})"
        note(f"{result.notice}: {out[-300:]}")
        return result
    code, target = await run([*GIT, "rev-parse", "FETCH_HEAD"], cwd=workdir, timeout=30)
    result.target = target.strip()
    if result.target == result.previous:
        note("self-deploy: the city already runs the project's latest commit")
        return result
    if result.target and result.target == state.get("failed"):
        note(f"self-deploy: {result.target[:10]} failed to deploy before; waiting for a newer commit")
        return result
    code, _ = await run([*GIT, "merge-base", "--is-ancestor", "HEAD", "FETCH_HEAD"], cwd=workdir, timeout=30)
    if code != 0:
        result.notice = ("Self-deploy: /srv/city/app has commits that the project's branch lacks; merge them into"
                         " the project (or deploy by hand)")
        note(result.notice)
        return result
    code, out = await run([*GIT, "merge", "--ff-only", "FETCH_HEAD"], cwd=workdir, timeout=60)
    if code:
        result.notice = "Self-deploy: fast-forward failed; deploy by hand"
        note(f"{result.notice}: {out[-300:]}")
        return result
    result.applied = True
    note(f"self-deploy: fast-forwarded {result.previous[:10]} -> {result.target[:10]}")
    return result


async def revert(previous: str, *, workdir: Path = APP) -> tuple[bool, str]:
    """Put /srv/city/app back to the commit it ran before a failed deploy (the tree is clean)."""
    code, out = await run([*GIT, "reset", "--keep", previous], cwd=workdir, timeout=60)
    return code == 0, out


def fix_job(target: str, log_tail: str) -> dict:
    """The job filed when a self-deploy fails: the patch run's log tail in its context."""
    return {
        "title": f"Self-deploy failed at {target[:10]}: fix",
        "goal": ("The nightly self-deploy of the city's main branch failed: the patch run did not end ok (tests on "
                 "the throwaway stack, an image build or a service rollout), so the city went back to the previous "
                 "commit. Find the cause in the log below and fix it on main (code or test, whichever is wrong)."),
        "context": "Last lines of the patch run's log:\n\n" + log_tail[-6000:] + (
            "\n\nDo NOT bump the version in pyproject.toml."),
        "done_criteria": ("1. The cause is fixed and explained in the report.\n"
                          "2. Run the FULL suite (python -m pytest -q) and report the pass/fail count: 0 failures."),
    }
