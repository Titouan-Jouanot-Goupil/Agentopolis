"""What every adapter shares: job file, progress log, git, prompt and report."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

WORK = Path(os.environ.get("CITY_WORK", "/work"))
LOGS = Path(os.environ.get("CITY_LOGS", "/logs"))
MAX_SUMMARY_LINES = 60


class AdapterError(Exception):
    pass


class Unreachable(AdapterError):
    """The model server or the provider cannot be reached: the network is gone."""


# A lost network, as Python, litellm, curl-like clients and Codex print it.
UNREACHABLE_RE = re.compile(
    r"connection refused|name or service not known|temporary failure in name resolution|network is unreachable"
    r"|no route to host|cannot connect to host|connect ?timeout|connection timed out|failed to lookup address"
    r"|dns error|error sending request for url", re.I)


def unreachable_fields(lines: list[str], code: int, context: re.Pattern | None = None, window: int = 40) -> dict:
    """The report fields of a lost network, or {} when the output shows none. A
    line is trusted when the CLI failed, or when it is the CLI's own client error
    (context): a job's own output may mention a refused connection."""
    for line in reversed(lines[-window:]):
        if UNREACHABLE_RE.search(line) and (code not in (0, 124) or (context and context.search(line))):
            return {"unreachable": True, "unreachable_message": " ".join(line.split())[:300]}
    return {}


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


def git_ok(*args: str) -> bool:
    """True if this git command succeeds (a test: cat-file -e, merge-base --is-ancestor)."""
    p = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=WORK, env=git_env(),
                       capture_output=True, text=True, timeout=120)
    return p.returncode == 0


def ensure_branch(branch: str) -> None:
    worker = os.environ.get("CITY_WORKER", "worker")
    git("config", "user.name", f"Agentopolis {worker}")       # CLIs read the identity from the config
    git("config", "user.email", "worker@example.invalid")
    current = git("rev-parse", "--abbrev-ref", "HEAD", check=False).strip()
    if current != branch:
        progress(f"switching to {branch} (was {current or 'unknown'})")
        git("checkout", "-B", branch)


def commit_leftovers(job_id: int, why: str = "changes left uncommitted by the worker") -> bool:
    """Commit whatever the CLI left uncommitted, so the next worker gets the real state."""
    if not git("status", "--porcelain").strip():
        return False
    git("add", "-A")
    git("commit", "-q", "-m", f"job {job_id}: {why}")
    progress(f"committed leftover changes ({why})")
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
    "handoff": "its worker stopped and handed it off",
    "patching": "the city patched its images",
    "oom": "its container hit its memory cap",
    "unreachable": "its worker lost its network",
    "docker": "the city could not reach Docker in time",
}
FINAL_REPORT = """Done: what you changed
  Not done: what is left, or nothing
  Tests: the checks you ran and their results, or none
  Confidence: high, medium or low
  Questions: for the planner, or none"""


def code_hash(root: Path | None = None) -> str:
    """A hash of this package's code (every .py file). Worker images carry their own
    copy of city/adapters: the dispatcher compares an image's hash with its own, so a
    worker image built before a city update never runs old adapter code unnoticed."""
    h = hashlib.sha256()
    for f in sorted((root or Path(__file__).parent).glob("*.py")):
        h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def answers_section(answers) -> list[str]:
    """The site owner's answers to questions jobs this one depends on asked: the
    only facts about them a worker may use."""
    lines: list[str] = []
    for block in answers or []:
        for qa in (block or {}).get("answers") or []:
            q, a = str(qa.get("question", "")).strip(), str(qa.get("answer", "")).strip()
            if q and a:
                lines += [f"- Q: {q[:1000]}", f"  A: {a[:4000]}"]
    if not lines:
        return []
    return ["", "## Facts from the owner (their own answers: use these, never invent others)", *lines]


def build_prompt(job: dict, *, commands: bool = True) -> str:
    """The job for the CLI. commands=False is for a CLI that edits files but runs
    no command (Aider, often with a small model): a short, imperative prompt, the
    handoff cut down to what is done and what is next, and no report form (small
    models fill the form in instead of doing the work)."""
    parts = [f"# Job {job['id']}: {job['title']}", "", "## Goal", job["goal"].strip()]
    if (job.get("context") or "").strip():
        parts += ["", "## Context", job["context"].strip()]
    if (job.get("done_criteria") or "").strip():
        parts += ["", "## Done when", job["done_criteria"].strip()]
    if job.get("kind") == "chat":            # a person waits: the question, without a job's rules and report form
        return "\n".join(parts + ["", "Reply with the answer only: no report, no heading, no commit."]) + "\n"
    parts += answers_section(job.get("answers"))
    if (job.get("planner_feedback") or "").strip():
        parts += ["", "## Feedback on the previous attempt", job["planner_feedback"].strip()]
    reason = job.get("resumed_from") or ("handoff" if job.get("previous_outcome") in ("handoff", "quota") else None)
    if not commands:
        return short_prompt(job, parts, reason)
    if reason:
        parts += earlier_work(job, reason)
    parts += [
        "",
        "## Rules",
        "- Work only inside this repository. Keep the change small and focused on the goal.",
        "- Commit after each step, with a message that says what the step did: another worker may have to take"
        " over at any time.",
        "- Do not invent facts, prices, names or sources.",
    ]
    parts += build_section(job)
    if reason:
        has_handoff = bool((job.get("pickup") or {}).get("handoff"))
        parts += ["", "## Your task now",
                  "Check what is already done against the files. Then do the remaining work now, starting with "
                  + ("the handoff's Next steps" if has_handoff else "what is still missing")
                  + ": change the files, one step at a time. Do not stop at a plan or a report."]
    parts += ["", "When the work is done, and only then, end your reply with this short report:", "  " + FINAL_REPORT]
    return "\n".join(parts) + "\n"


def build_section(job: dict) -> list[str]:
    """When the city mounted the project's dependencies (read-only node_modules)."""
    build = job.get("build") or {}
    if not build.get("node_modules"):
        return []
    lines = ["", "## Build",
             "- The project's dependencies are already installed in node_modules, read-only, by the city. Never run"
             " npm install, npm ci or another install, and do not add a dependency unless the job asks for it."]
    if (build.get("build_cmd") or "").strip():
        lines.append(f"- Before your last commit, run `{build['build_cmd'].strip()}` and fix what your change broke."
                     " Errors that were there before your change: leave them, and name them in your report.")
    return lines


def handoff_section(text: str, name: str, limit: int = 800) -> str:
    """One section of a handoff ("Done", "Next steps"), without its heading."""
    m = re.search(rf"^#+\s*{re.escape(name)}\b[^\n]*\n(.*?)(?=^#+\s|\Z)", text or "", re.M | re.S | re.I)
    body = m[1].strip() if m else ""
    return body[:limit].rstrip() + ("…" if len(body) > limit else "")


SHORT_PROGRESS = 1000          # chars of the progress log in a short prompt, when no model wrote the handoff


def short_prompt(job: dict, parts: list[str], reason: str | None) -> str:
    rules = ["- Work only inside this repository. Keep the change small and focused on the goal.",
             "- Do not invent facts, prices, names or sources.",
             "- You can edit and create files, but not run commands: skip a step that only runs a command"
             " (a sleep, a build)."]
    if reason:
        pk = job.get("pickup") or {}
        done = handoff_section(pk.get("handoff", ""), "Done")
        nxt = handoff_section(pk.get("handoff", ""), "Next steps")
        why = RESUME_REASONS.get(reason, "it was stopped")
        parts += ["", "## Already done by an earlier worker (committed)",
                  f"An earlier run stopped before the end ({why})."
                  + ("\n\n" + done if done else " Its work is in the files.")]
        if pk.get("notes"):
            parts += ["", "Note: " + " ".join(pk["notes"])]
        handoff = pk.get("handoff") or ""
        if (pk.get("progress") or "").strip() and (not handoff or "_Written by the city" in handoff[:400]):
            parts += ["", "## The city's log of the earlier runs (end)", pk["progress"].strip()[-SHORT_PROGRESS:]]
        parts += ["", "## Rules", *rules, "", "## Your task now",
                  (nxt + "\n\n" if nxt else "Do what the goal still needs.\n\n")
                  + "Write the files now, without redoing what is done. Then reply with one line: what you changed."]
    else:
        parts += ["", "## Rules", *rules, "",
                  "When you are done, reply with a short summary: what you changed, what is left, any question."]
    return "\n".join(parts) + "\n"


def earlier_work(job: dict, reason: str) -> list[str]:
    """The pickup routine, with the handoff and the city's check (job["pickup"])."""
    why = RESUME_REASONS.get(reason, "it was stopped")
    base = job.get("base_commit") or ""
    log_cmd = f"git log --stat {base[:12]}..HEAD" if re.fullmatch(r"[0-9a-f]{40,64}", base) else "git log --stat"
    pk = job.get("pickup") or {}
    has_handoff = bool(pk.get("handoff"))
    parts = ["", "## Earlier work on this job",
             f"An earlier run started this job and stopped before the end ({why}). Its work is in this"
             " repository, committed or not. Pick it up like this:",
             f"1. Read {'the handoff and ' if has_handoff else ''}the city's progress log below.",
             f"2. Check `{log_cmd}`, `git status` and the files.",
             f"3. Check that {'the handoff' if has_handoff else 'the log'} matches the files. Note any mismatch"
             " in your final report.",
             f"4. Continue from {'its Next steps' if has_handoff else 'what is still missing'}, without redoing"
             " the finished steps."]
    if pk.get("notes"):
        parts += ["", "The city's check: " + " ".join(pk["notes"])]
    if has_handoff:
        parts += ["", "### Handoff from the previous worker", "", pk["handoff"]]
    elif pk:
        parts += ["", "No handoff was written: the earlier run was stopped without warning."]
    if pk.get("progress"):
        parts += ["", "### The city's progress log (latest lines)", "", pk["progress"]]
    return parts


_FINAL_KEY = re.compile(r"^\s*(?:[-*]\s*)?\**\s*(done|not done|tests|confidence|questions)\s*\**\s*:\s*\**\s*(.*)$", re.I)


def parse_final(summary: str) -> dict:
    """tests, confidence and questions from the worker's final report, when it used
    the asked form. Missing parts are left out."""
    found: dict[str, list[str]] = {}
    key = None
    for line in (summary or "").splitlines():
        m = _FINAL_KEY.match(line)
        if m:
            key = m[1].lower()
            found[key] = [m[2].strip()] if m[2].strip() else []
        elif key and line.strip() and line[:1] in (" ", "\t", "-", "*"):
            found[key].append(line.strip().lstrip("-* ").strip())
        else:
            key = None
    out: dict = {}
    tests = " ".join(found.get("tests") or []).strip()
    if tests:
        out["tests"] = tests[:500]
    conf = " ".join(found.get("confidence") or []).strip().lower()
    for level in ("high", "medium", "low"):
        if conf.startswith(level):
            out["confidence"] = level
            break
    questions = [q for q in (found.get("questions") or []) if q and q.lower().rstrip(".") not in ("none", "no", "n/a")]
    if questions:
        out["questions"] = [q[:500] for q in questions[:10]]
    return out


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


NEW_FILE_EXT = ("md", "txt", "rst", "py", "js", "mjs", "ts", "tsx", "jsx", "json", "toml", "yaml", "yml", "ini",
                "cfg", "html", "css", "scss", "sh", "sql", "csv", "rs", "go", "java", "kt", "c", "h", "cpp", "hpp",
                "rb", "php", "lua", "vue", "svelte")
NEW_FILE_RE = re.compile(r"(?<![\w./-])((?:[\w-]+/)*[\w-][\w.-]*\.(?:" + "|".join(NEW_FILE_EXT) + r"))(?![\w/-])")


def new_files_named(text: str, limit: int = 5) -> list[str]:
    """Files the text names that do not exist yet: a CLI that edits only the files
    it is given (Aider with a small model) is told to create them."""
    found: list[str] = []
    for m in NEW_FILE_RE.finditer(text or ""):
        path = m[1]
        if path in found or path.startswith((".", "-")) or "/." in path:
            continue
        full = WORK / path
        if full.exists() or full.is_symlink():
            continue
        found.append(path)
        if len(found) >= limit:
            break
    return found


def drop_empty_new_files(paths: list[str]) -> None:
    """Remove the files a CLI created empty and left untracked: nothing was written."""
    for path in paths:
        full = WORK / path
        try:
            if full.is_file() and not full.is_symlink() and full.stat().st_size == 0 \
                    and not git_ok("ls-files", "--error-unmatch", "--", path):
                full.unlink()
        except OSError:
            pass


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
    ]
    if report.get("tokens_used"):
        lines.append(f"- Tokens: {report['tokens_used']:,}")
    if report.get("handoff"):
        lines.append(f"- Handoff: written by the {report.get('handoff_by')}, in HANDOFF.md next to this report")
    lines += ["", "## Files changed"]
    for f in report.get("files", []) or ["none"]:
        lines.append(f"- {f['path']} (+{f['added']} -{f['deleted']})" if isinstance(f, dict) else f"- {f}")
    lines += ["", "## Summary", "", report.get("summary") or "(none)"]
    if report.get("questions"):
        lines += ["", "## Questions", ""] + [f"- {q}" for q in report["questions"]]
    if report.get("error"):
        lines += ["", "## Error", "", report["error"]]
    (LOGS / "REPORT.md").write_text("\n".join(lines) + "\n")


def signal_group(proc: subprocess.Popen, sig: int) -> None:
    """A signal to the CLI and every command it started (its own session)."""
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        try:
            proc.send_signal(sig)
        except ProcessLookupError:
            pass


def interrupt(proc: subprocess.Popen, grace_int: float = 10, grace_term: float = 5) -> None:
    """Stop the CLI as Ctrl-C would, so it can end cleanly, then insist."""
    for sig, wait in ((signal.SIGINT, grace_int), (signal.SIGTERM, grace_term)):
        if proc.poll() is not None:
            return
        signal_group(proc, sig)
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            pass
    signal_group(proc, signal.SIGKILL)


def run_streaming(cmd: list[str], env: dict, timeout: float, *, cwd: str | Path | None = None,
                  stdin_path: str | None = None, echo=print, watch=None) -> tuple[int, list[str]]:
    """Run a CLI, echo its output line by line to stdout and the progress log.
    Returns (exit code, all output lines). 124 means it hit the time limit.
    The time limit is checked by a timer, so a silent CLI is stopped too.
    watch (a handoff.Watch) sees every line, and every few seconds may ask the CLI
    to stop early (the budget reserve, a stop request): watch.stop_reason says why."""
    global _stopped_by_city
    _stopped_by_city = False
    out: list[str] = []
    stdin = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
    try:
        with (LOGS / "progress.log").open("a", encoding="utf-8") as plog:
            proc = subprocess.Popen(cmd, cwd=cwd or WORK, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=stdin, text=True, errors="replace", bufsize=1, start_new_session=True)
            expired = threading.Event()
            finished = threading.Event()

            def stop() -> None:
                expired.set()
                signal_group(proc, signal.SIGKILL)

            def ticker() -> None:
                while not finished.wait(getattr(watch, "poll_s", 3)):
                    try:
                        reason = watch.tick()
                    except Exception as exc:  # noqa: BLE001 - watching never breaks the run
                        progress(f"watch error: {type(exc).__name__}: {exc}")
                        continue
                    if reason:
                        interrupt(proc)
                        return

            timer = threading.Timer(timeout, stop)
            timer.daemon = True
            timer.start()
            watcher = threading.Thread(target=ticker, daemon=True) if watch is not None else None
            if watcher:
                watcher.start()
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    line = strip_ansi(line.rstrip("\n"))
                    out.append(line)
                    echo(line, flush=True)
                    plog.write(line + "\n")
                    plog.flush()
                    if watch is not None:
                        try:
                            watch.line(line)
                        except Exception:  # noqa: BLE001
                            pass
                code = proc.wait()
            finally:
                timer.cancel()
                finished.set()
                if watcher:
                    watcher.join(timeout=30)
            if expired.is_set():
                progress(f"stopped: over the {int(timeout)} s time limit")
                return 124, out
            _stopped_by_city = bool(getattr(watch, "stop_reason", None))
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


# Claude Code's own words, in its container's clock (UTC): "resets 3:45pm", "resets Mon 12:00am",
# "resets Dec 24, 5pm (UTC)".
_RESETS_RE = re.compile(r"\bresets\s+(?:at\s+)?(?:(?P<wd>mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
                        r"(?:(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+"
                        r"(?:at\s+)?)?(?P<h>\d{1,2})(?::(?P<mi>\d{2}))?\s*(?P<ap>[ap])m\b", re.I)
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _resets_time(m: re.Match, now: datetime) -> datetime | None:
    hour, minute = int(m["h"]), int(m["mi"] or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    at = now.replace(hour=hour % 12 + (12 if m["ap"].lower() == "p" else 0), minute=minute, second=0, microsecond=0)
    if m["mon"]:
        try:
            at = at.replace(month=_MONTHS[m["mon"].lower()], day=int(m["day"]))
        except ValueError:
            return None
        return at if at > now else at.replace(year=at.year + 1)
    if m["wd"]:
        at += timedelta(days=(_WEEKDAYS.index(m["wd"].lower()) - now.weekday()) % 7)
        return at if at > now else at + timedelta(days=7)
    return at if at > now else at + timedelta(days=1)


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
        if (m := _RESETS_RE.search(line)) and (at := _resets_time(m, now)):
            return at
    return None


_ERROR_LINE = re.compile(r"^\W*(?:error|fatal|failed)\b", re.I)
_stopped_by_city = False            # the last run_streaming ended because the city asked it to


def cli_says(line: str, pattern: re.Pattern) -> bool:
    """True when the line is the CLI's own message, not a model's sentence about one: it starts
    as an error, or with the message itself ("Fixed: the usage limit reached text" does not)."""
    return bool(pattern.search(line) and (_ERROR_LINE.match(line) or pattern.match(line.lstrip(" \t■✗✘×•*>[]!⚠"))))


def quota_fields(lines: list[str], hit: re.Pattern, generic: re.Pattern | None, code: int,
                 window: int = 60) -> dict:
    """The report fields of a quota stop, or {} when the output shows none.
    hit: a message only a quota stop prints; generic: a looser pattern. The output also holds
    the model's own words, and jobs do write about limits: when the CLI succeeded, or the city
    stopped it, only a line that is the CLI's own message counts."""
    tail = lines[-window:]
    if code == 0 or _stopped_by_city:
        hits = [ln for ln in reversed(tail) if cli_says(ln, hit)]
    else:
        hits = [ln for ln in reversed(tail) if hit.search(ln)]
        if not hits and generic is not None and code != 124:
            hits = [ln for ln in reversed(tail[-20:]) if generic.search(ln)]
    if not hits:
        return {}
    line = next((ln for ln in hits if quota_reset([ln])), hits[0])      # the line that gives the time, if any
    at = quota_reset(tail)
    return {"quota": True, "resets_at": at.isoformat(timespec="seconds") if at else None,
            "quota_message": " ".join(line.split())[:300]}
