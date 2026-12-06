"""What every adapter shares: job file, progress log, git, prompt and report."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

WORK = Path(os.environ.get("CITY_WORK", "/work"))
LOGS = Path(os.environ.get("CITY_LOGS", "/logs"))
MAX_SUMMARY_LINES = 60


class AdapterError(Exception):
    pass


# Terminal escape sequences (colors, cursor moves, titles, links) and other
# control characters. Some CLIs print colors even with NO_COLOR (Codex's sign-in
# screen does), and the website would show them as junk like "[90m".
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]"           # CSI: colors, cursor moves
                      r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC: titles, hyperlinks
                      r"|\x1b[ -/]*[0-~]"                 # other escapes
                      r"|\x9b[0-?]*[ -/]*[@-~]"           # 8-bit CSI
                      r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]")    # other control characters


def strip_ansi(text: str) -> str:
    """The text without terminal escape sequences or control characters (tabs and newlines stay)."""
    return _ESCAPES.sub("", text)


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def progress(message: str) -> None:
    """One line in the progress log and on stdout (the dispatcher shows stdout live)."""
    line = f"[{now()}] {message}"
    print(line, flush=True)
    with (LOGS / "progress.log").open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_job() -> dict:
    try:
        job = json.loads((LOGS / "job.json").read_text())
    except (OSError, ValueError) as exc:
        raise AdapterError(f"cannot read /logs/job.json: {exc}") from None
    for key in ("id", "title", "goal", "branch"):
        if key not in job:
            raise AdapterError(f"job.json has no {key!r}")
    return job


def git_env() -> dict:
    worker = os.environ.get("CITY_WORKER", "worker")
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": f"Agentopolis {worker}", "GIT_AUTHOR_EMAIL": "worker@example.invalid",
        "GIT_COMMITTER_NAME": f"Agentopolis {worker}", "GIT_COMMITTER_EMAIL": "worker@example.invalid",
        "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
    })
    return env


def git(*args: str, check: bool = True) -> str:
    p = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=WORK, env=git_env(),
                       capture_output=True, text=True, timeout=300)
    if check and p.returncode != 0:
        raise AdapterError(f"git {args[0]} failed: {p.stderr.strip()[-300:]}")
    return p.stdout


def ensure_branch(branch: str) -> None:
    worker = os.environ.get("CITY_WORKER", "worker")
    git("config", "user.name", f"Agentopolis {worker}")       # CLIs read the identity from the config
    git("config", "user.email", "worker@example.invalid")
    current = git("rev-parse", "--abbrev-ref", "HEAD", check=False).strip()
    if current != branch:
        progress(f"switching to {branch} (was {current or 'unknown'})")
        git("checkout", "-B", branch)


def commit_leftovers(job_id: int) -> bool:
    """Commit whatever the CLI left uncommitted, so the next worker gets the real state."""
    if not git("status", "--porcelain").strip():
        return False
    git("add", "-A")
    git("commit", "-q", "-m", f"job {job_id}: changes left uncommitted by the worker")
    progress("committed leftover changes")
    return True


def diff_summary(base: str | None) -> dict:
    if not base or not re.fullmatch(r"[0-9a-f]{40,64}", base):
        return {"commits": None, "files": []}
    commits = int(git("rev-list", "--count", f"{base}..HEAD").strip() or 0)
    files = []
    for line in git("diff", "--numstat", "--no-renames", base, "HEAD").splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            files.append({"path": parts[2], "added": int(parts[0]) if parts[0].isdigit() else None,
                          "deleted": int(parts[1]) if parts[1].isdigit() else None})
    return {"commits": commits, "files": files[:300]}


def build_prompt(job: dict) -> str:
    parts = [f"# Job {job['id']}: {job['title']}", "", "## Goal", job["goal"].strip()]
    if (job.get("context") or "").strip():
        parts += ["", "## Context", job["context"].strip()]
    if (job.get("done_criteria") or "").strip():
        parts += ["", "## Done when", job["done_criteria"].strip()]
    if (job.get("planner_feedback") or "").strip():
        parts += ["", "## Feedback on the previous attempt", job["planner_feedback"].strip()]
    parts += [
        "",
        "## Rules",
        "- Work only inside this repository. Keep the change small and focused on the goal.",
        "- Do not invent facts, prices, names or sources.",
        "- When you are done, reply with a short summary: what you changed, what is left, any question.",
    ]
    return "\n".join(parts) + "\n"


def mentioned_files(text: str, limit: int = 10) -> list[str]:
    """Tracked files the job's text names, so the CLI can edit them."""
    tracked = git("ls-files", check=False).splitlines()
    found = []
    for path in tracked:
        name = path.rsplit("/", 1)[-1]
        if path in text or (len(name) >= 4 and re.search(rf"(?<![\w./-]){re.escape(name)}(?![\w-])", text)):
            found.append(path)
        if len(found) >= limit:
            break
    return found


def write_report(report: dict) -> None:
    (LOGS / "report.json").write_text(json.dumps(report, indent=2))
    lines = [
        f"# Report: job {report.get('job_id')}",
        "",
        f"- Outcome: {report.get('outcome')}",
        f"- Worker: {report.get('worker')} ({report.get('adapter')}, {report.get('model')})",
        f"- Exit code: {report.get('exit_code')}, {report.get('duration_s')} s",
        f"- Commits: {report.get('commits')}",
        f"- Tests: {report.get('tests')}",
        f"- Confidence: {report.get('confidence')}",
        "",
        "## Files changed",
    ]
    for f in report.get("files", []) or ["none"]:
        lines.append(f"- {f['path']} (+{f['added']} -{f['deleted']})" if isinstance(f, dict) else f"- {f}")
    lines += ["", "## Summary", "", report.get("summary") or "(none)"]
    if report.get("error"):
        lines += ["", "## Error", "", report["error"]]
    (LOGS / "REPORT.md").write_text("\n".join(lines) + "\n")


def run_streaming(cmd: list[str], env: dict, timeout: float, *, cwd: str | Path | None = None,
                  stdin_path: str | None = None, echo=print) -> tuple[int, list[str]]:
    """Run a CLI, echo its output line by line to stdout and the progress log.
    Returns (exit code, all output lines). 124 means it hit the time limit.
    The time limit is checked by a timer, so a silent CLI is stopped too."""
    import threading

    out: list[str] = []
    stdin = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
    try:
        with (LOGS / "progress.log").open("a", encoding="utf-8") as plog:
            proc = subprocess.Popen(cmd, cwd=cwd or WORK, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=stdin, text=True, errors="replace", bufsize=1)
            expired = threading.Event()

            def stop() -> None:
                expired.set()
                proc.kill()

            timer = threading.Timer(timeout, stop)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    line = strip_ansi(line.rstrip("\n"))
                    out.append(line)
                    echo(line, flush=True)
                    plog.write(line + "\n")
                    plog.flush()
                code = proc.wait()
            finally:
                timer.cancel()
            if expired.is_set():
                progress(f"stopped: over the {int(timeout)} s time limit")
                return 124, out
            return code, out
    finally:
        if stdin_path:
            stdin.close()


NOISE = re.compile(r"^(Analytics have been permanently disabled|Update git (name|email) with|HTTPSConnectionPool"
                   r"|Aider v\d|Model: |Git repo: |Repo-map: |Tokens: )")


def summary_from(lines: list[str]) -> str:
    """The CLI's last useful lines: its answer, without banners and offline warnings."""
    useful = [ln for ln in lines if ln.strip() and not NOISE.match(ln.strip())]
    return "\n".join(useful[-MAX_SUMMARY_LINES:])[-8000:]


def fail(message: str) -> None:
    print(f"adapter error: {message}", file=sys.stderr, flush=True)
