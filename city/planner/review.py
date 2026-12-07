"""Automatic reviews: a headless planner run, started by the dispatcher. Standard library only.

    python -m city.planner idle <minutes>
        exit 0 when the admin's planner session has been quiet that long and no
        review runs; exit 1 (and says why) otherwise
    python -m city.planner review --id N --jobs 1,2 --new 2 --minutes 40
        one review run: `claude -p` in /srv/city/projects with the city's rules,
        then one line "CITY-RESULT {json}" (status done | failed | busy | limit)

The dispatcher decides when (jobs reached review, the gap and the daily cap in
settings.toml). It runs `idle` by docker exec in the planner container, where
the admin's tmux session lives. It runs `review` in a short-lived container of
its own from the planner image: the planner's home volume (the same claude.ai
login), the projects and the city tools, but none of the planner's access to the
city (no Docker socket, no city code, no push key), because an unattended run
reads text written by workers. Claude Code runs on the Pro limits, never an API
key. A limit message ("You've
hit your session limit · resets 3:45pm") is a sleep until that time, never a
reason to use another path.

The run keeps no session (--no-session-persistence), so `claude --continue` in
the admin's terminal never picks it up; its transcript is kept in
~/reviews/<id>.jsonl (stream-json), the last 50 runs.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from city.planner.__main__ import PAID_ENV, PROJECTS, SESSION, paid_problems

LOCK = Path(os.environ.get("CITY_REVIEW_LOCK", "/tmp/city-review.lock"))
KEEP_TRANSCRIPTS = 50
MAX_SUMMARY = 4000
LIMIT_RE = re.compile(r"hit your (?:[\w-]+ )?limit|usage limit reached|out of extra usage|spend limit", re.I)
RESET_RE = re.compile(r"resets\s+(?:at\s+)?(?:(mon|tue|wed|thu|fri|sat|sun)\w*\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?",
                      re.I)
LOGIN_RE = re.compile(r"/login|not logged in|invalid api key|oauth token|authentication", re.I)
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

PROMPT = """\
Automatic review run, started by the city, not by the admin. Jobs in review: {jobs} (new since the last run: {new}).
Nobody watches this run and nobody can answer a question. Follow the city's rules (/etc/claude-code/CLAUDE.md) and
the notes in /srv/city/projects/CLAUDE.md.

Do this, then stop:
1. For each job in review: get_report, then check its done criteria against its branch in <project>/repo
   (git log --stat and git diff from its base commit). Read the city's build check (`build` in the report) when
   there is one; a build still running is not a failure: leave that job for the next run.
2. Accept and merge (git merge --no-ff into the default branch of <project>/repo) each job that meets its criteria
   and builds. Retry with precise feedback each one that does not; paste the build error when its build failed.
   Split a job that came back more than twice. A build broken by something the job did not touch: accept the job if
   it is right, and file one job to fix the build.
3. Leave in review a job that needs the admin (a decision that is theirs, a preview to look at), and say why under
   "## For the admin" in /srv/city/projects/CLAUDE.md.
4. When all the jobs of a goal are accepted and merged and the build passes, and list_projects shows the project
   allows pull requests, open one with open_pull_request (one per goal; it builds the branch before pushing).
5. Update the project's notes in /srv/city/projects/CLAUDE.md. End with a summary of at most 8 lines: accepted,
   retried, split, new jobs, pull requests, and what waits for the admin.

Never push with git yourself, never ask for paid workers or API keys. Be brief: this run uses the admin's Pro limits.
"""


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def result(status: str, **fields) -> int:
    print("CITY-RESULT " + json.dumps({"status": status, **fields}, ensure_ascii=False), flush=True)
    return 0


# ---------- is the admin using the planner? ----------

def session_activity() -> int | None:
    """When the admin's tmux session last had input or output (epoch seconds), or None without a session."""
    try:
        p = subprocess.run(["tmux", "display-message", "-p", "-t", SESSION, "#{session_activity}"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    value = p.stdout.strip()
    return int(value) if p.returncode == 0 and value.isdigit() else None


def review_running() -> bool:
    try:
        fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)                     # closing drops the lock taken just now
    return False


def busy_reason(idle_minutes: int, now: float | None = None) -> str | None:
    now = time.time() if now is None else now
    if review_running():
        return "a review is already running"
    last = session_activity()
    if last is not None and now - last < idle_minutes * 60:
        return f"the admin used the planner {int((now - last) // 60)} min ago"
    return None


def idle(argv: list[str]) -> int:
    minutes = int(argv[0]) if argv and argv[0].isdigit() else 10
    why = busy_reason(minutes)
    if why:
        print(f"busy: {why}", flush=True)
        return 1
    print("idle", flush=True)
    return 0


# ---------- the limit message ----------

def reset_time(text: str, now: datetime) -> datetime:
    """The reset in a limit message ("resets 3:45pm", "resets Mon 12:00am"), in this
    container's clock (UTC); one hour from now when it cannot be read."""
    m = RESET_RE.search(text or "")
    if not m:
        return now + timedelta(hours=1)
    day, hour, minute, ampm = m.group(1), int(m.group(2)), int(m.group(3) or 0), (m.group(4) or "").lower()
    if hour > 23 or minute > 59 or (ampm and not 1 <= hour <= 12):
        return now + timedelta(hours=1)
    if ampm:
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day:
        at += timedelta(days=(WEEKDAYS.index(day.lower()[:3]) - now.weekday()) % 7)
    while at <= now:
        at += timedelta(days=7 if day else 1)
    return at + timedelta(minutes=2)          # a little after the reset


def classify(final: dict | None, texts: list[str], code: int | None, now: datetime) -> dict:
    """The run's outcome from Claude Code's last stream-json message (type "result")."""
    text = (final or {}).get("result") if isinstance((final or {}).get("result"), str) else ""
    errored = final is None or bool(final.get("is_error")) or (final.get("subtype") not in (None, "success"))
    blob = "\n".join([text, *texts[-5:]])
    if errored and LIMIT_RE.search(blob):
        return {"status": "limit", "resets_at": reset_time(blob, now).isoformat(), "summary": text[-MAX_SUMMARY:],
                "error": (LIMIT_RE.search(blob).group(0))}
    if final is None:
        return {"status": "failed", "error": ("Claude Code ended without a result"
                                              + (f" (exit code {code})" if code is not None else "")
                                              + ": " + " / ".join(t[-200:] for t in texts[-3:]))[:1500]}
    if errored:
        hint = " Sign in again on the Planner page (/login)." if LOGIN_RE.search(blob) else ""
        return {"status": "failed", "turns": final.get("num_turns"),
                "error": (f"{final.get('subtype') or 'error'}: {text[-1000:]}" + hint)[:1500]}
    return {"status": "done", "turns": final.get("num_turns"), "summary": text[-MAX_SUMMARY:]}


# ---------- one run ----------

def claude_command(prompt: str) -> list[str]:
    return ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--no-session-persistence"]


def prune_transcripts(folder: Path, keep: int = KEEP_TRANSCRIPTS) -> None:
    files = sorted(folder.glob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[keep:]:
        f.unlink(missing_ok=True)


def ids(value: str) -> list[int]:
    return [int(x) for x in (value or "").split(",") if x.strip().isdigit()][:200]


def review(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2]))
    rid = int(args.get("--id", "0")) if args.get("--id", "0").isdigit() else 0
    jobs, new = ids(args.get("--jobs", "")), ids(args.get("--new", ""))
    minutes = int(args.get("--minutes", "40")) if args.get("--minutes", "40").isdigit() else 40
    problems = paid_problems()
    if problems:
        return result("failed", error="refused, this could bill an API: " + "; ".join(problems))
    if not jobs:
        return result("failed", error="no job to review")
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return result("busy", summary="a review is already running")
    try:
        last = session_activity()
        if last is not None and time.time() - last < 60:
            return result("busy", summary="the admin is using the planner")
        return run(rid, jobs, new, minutes)
    finally:
        os.close(fd)


def run(rid: int, jobs: list[int], new: list[int], minutes: int) -> int:
    home = Path(os.environ.get("HOME", "/home/planner"))
    folder = home / "reviews"
    folder.mkdir(mode=0o700, exist_ok=True)
    transcript = folder / f"{rid or int(time.time())}.jsonl"
    prompt = PROMPT.format(jobs=", ".join(map(str, jobs)), new=", ".join(map(str, new)) or "none")
    env = {k: v for k, v in os.environ.items() if k not in PAID_ENV}
    say(f"review {rid}: claude -p in {PROJECTS} (jobs {jobs})")
    final, texts, code = None, [], None
    deadline = time.monotonic() + minutes * 60
    with open(transcript, "w", encoding="utf-8") as log:
        try:
            p = subprocess.Popen(claude_command(prompt), cwd=str(PROJECTS), env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        except OSError as exc:
            return result("failed", error=f"claude does not start: {exc}")

        def stop(*_):
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        signal.signal(signal.SIGALRM, stop)
        signal.alarm(max(60, minutes * 60))
        try:
            for line in p.stdout:                      # type: ignore[union-attr]
                log.write(line)
                log.flush()
                try:
                    msg = json.loads(line)
                except ValueError:
                    if line.strip():
                        texts.append(line.strip()[-500:])
                    continue
                if isinstance(msg, dict) and msg.get("type") == "result":
                    final = msg
                elif isinstance(msg, dict) and msg.get("type") == "assistant":
                    for block in (msg.get("message") or {}).get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                            texts.append(str(block["text"])[-500:])
                    del texts[:-20]
            code = p.wait(timeout=30)
        finally:
            signal.alarm(0)
            if p.poll() is None:
                stop()
                p.wait(timeout=30)
    prune_transcripts(folder)
    out = classify(final, texts, code, datetime.now(UTC))
    if time.monotonic() > deadline and out["status"] != "done":
        out = {"status": "failed", "error": f"stopped after {minutes} minutes", "summary": out.get("summary", "")}
    out["transcript"] = str(transcript)
    return result(out.pop("status"), **out)
