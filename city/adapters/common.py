"""What every adapter shares: job file, progress log, git, prompt and report."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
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


RESUME_REASONS = {
    "quota": "its worker ran out of quota",
    "killed": "its container was stopped",
    "reboot": "the city restarted",
    "lease_expired": "its worker stopped answering",
}


def build_prompt(job: dict) -> str:
    parts = [f"# Job {job['id']}: {job['title']}", "", "## Goal", job["goal"].strip()]
    if (job.get("context") or "").strip():
        parts += ["", "## Context", job["context"].strip()]
    if (job.get("done_criteria") or "").strip():
        parts += ["", "## Done when", job["done_criteria"].strip()]
    if (job.get("planner_feedback") or "").strip():
        parts += ["", "## Feedback on the previous attempt", job["planner_feedback"].strip()]
    if job.get("resumed_from"):
        why = RESUME_REASONS.get(job["resumed_from"], "it was stopped")
        base = job.get("base_commit") or ""
        log_cmd = f"git log --stat {base[:12]}..HEAD" if re.fullmatch(r"[0-9a-f]{40,64}", base) else "git log --stat"
        parts += ["", "## Earlier work on this job",
                  f"An earlier run started this job and stopped before the end ({why}). Its work is in this"
                  f" repository, committed or not. First run `{log_cmd}` and `git status`, and check what is"
                  " already done. Then finish the job without redoing the finished steps."]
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


# ---------- quotas: when may the worker try again? ----------
#
# Read from the CLI's own message. Times without a zone are UTC: worker
# containers set no TZ, so Codex prints its "Try again at 3:12 PM" in UTC too.

_UNIT = r"(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s|ms)"
_SPAN = rf"(?:\d+(?:\.\d+)?\s*{_UNIT}(?![a-z])[\s,]*(?:and\s+)?)+"      # also "7m12.5s"
_IN_RE = re.compile(rf"\b(?:try again|retry|resets?)\s+(?:in|after)\s+({_SPAN})", re.I)
_PART_RE = re.compile(rf"(\d+(?:\.\d+)?)\s*({_UNIT})(?![a-z])", re.I)
_RETRY_AFTER_RE = re.compile(r"retry-after[\"']?\s*[:=]\s*[\"']?(\d{1,7})(?!\d|\s*[:.]\d)", re.I)
_RETRY_DELAY_RE = re.compile(r"[\"']?retryDelay[\"']?\s*:\s*[\"'](\d+(?:\.\d+)?)s[\"']", re.I)
_ISO_RE = re.compile(r"\b(?:try again|retry|resets?)\s+(?:at|after|on)\s+"
                     r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)", re.I)
_AT_RE = re.compile(r"\b(?:try again|retry|resets?)\s+at\s+"
                    r"(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4}),?\s+)?"
                    r"(?P<h>\d{1,2}):(?P<mi>\d{2})\s*(?P<ap>[AaPp]\.?[Mm]\.?)?", re.I)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), 1)}
_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def _span_seconds(text: str) -> float:
    total = 0.0
    for number, unit in _PART_RE.findall(text):
        u = unit.lower()
        total += float(number) * (0.001 if u == "ms" else _SECONDS["m" if u.startswith("mi") else u[0]])
    return total


def _clock_time(m: re.Match, now: datetime) -> datetime | None:
    hour, minute = int(m["h"]), int(m["mi"])
    if m["ap"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if m["ap"][0].lower() == "p" else 0)
    if hour > 23 or minute > 59:
        return None
    try:
        if m["mon"]:
            month = _MONTHS.get(m["mon"][:3].lower())
            return datetime(int(m["year"]), month, int(m["day"]), hour, minute, tzinfo=UTC) if month else None
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return None
    return at if at > now else at + timedelta(days=1)       # a clock time already past means tomorrow


def quota_reset(lines: list[str], now: datetime | None = None) -> datetime | None:
    """When the quota or rate limit in these lines ends (UTC), from the latest line
    that says so: "try again in 2 hours 13 minutes", "retry in 37.5s", "Retry-After:
    120", "retryDelay": "37s", "Try again at 3:12 PM", "Try again at Dec 7th, 2026
    3:12 PM", "resets at 2026-12-07T10:00:00Z". None if no line gives a time."""
    now = now or datetime.now(UTC)
    for line in reversed(lines):
        if m := _ISO_RE.search(line):
            try:
                at = datetime.fromisoformat(m[1].replace(" ", "T").replace("Z", "+00:00"))
            except ValueError:
                at = None
            if at:
                return at if at.tzinfo else at.replace(tzinfo=UTC)
        for rx in (_IN_RE, _RETRY_DELAY_RE):
            if m := rx.search(line):
                seconds = _span_seconds(m[1]) if rx is _IN_RE else float(m[1])
                if seconds > 0:
                    return now + timedelta(seconds=seconds)
        if m := _RETRY_AFTER_RE.search(line):
            return now + timedelta(seconds=int(m[1]))
        if (m := _AT_RE.search(line)) and (at := _clock_time(m, now)):
            return at
    return None


def quota_fields(lines: list[str], hit: re.Pattern, generic: re.Pattern | None, code: int,
                 window: int = 60) -> dict:
    """The report fields of a quota stop, or {} when the output shows none.
    hit: a message only a quota stop prints, trusted at any exit code; generic: a
    looser pattern, trusted only when the CLI failed (a job's own output may
    mention rate limits)."""
    tail = lines[-window:]
    hits = [ln for ln in reversed(tail) if hit.search(ln)]
    if not hits and generic is not None and code not in (0, 124):
        hits = [ln for ln in reversed(tail) if generic.search(ln)]
    if not hits:
        return {}
    line = next((ln for ln in hits if quota_reset([ln])), hits[0])      # the line that gives the time, if any
    at = quota_reset(tail)
    return {"quota": True, "resets_at": at.isoformat(timespec="seconds") if at else None,
            "quota_message": " ".join(line.split())[:300]}
