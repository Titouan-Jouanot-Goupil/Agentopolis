"""Handoffs: what lets any worker, on any model, continue a job another one started.

- PROGRESS.md in /logs: the city's own record of every run (start, the commands
  the CLI ran, each commit, the end). Written by this code as things happen, so it
  costs no token and survives a quota error, a kill or a reboot.
- The budget reserve: a run stops at 85% of its time budget (or of the job's token
  budget, for a CLI that reports tokens as it goes) and spends the rest having the
  model write HANDOFF.md. A stop request from the dispatcher (the worker was
  disabled) waits for the current step's commit first.
- HANDOFF.md lives in /logs, never on the job's branch, so an accepted merge never
  carries it. The model writes it in the repository; the city moves it out, and
  writes one itself from git and the progress log when the model cannot (a quota,
  an error, no time left). Either way it ends with the city's own facts, among
  them the branch head, which the next worker's pickup check compares.
"""

from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path

from city.adapters import common
from city.adapters.common import git, now, progress

RESERVE = 0.85                 # stop at 85% of the budget; the rest is for the handoff
MIN_HANDOFF_S = 90             # time kept for the handoff, at least ...
MAX_HANDOFF_S = 600            # ... and at most
MIN_MODEL_HANDOFF_S = 30       # less time left than this: the city writes the handoff alone
STOP_FILE = "STOP"             # written by the dispatcher in /logs: finish the step, hand off
STOP_GRACE_S = 180             # how long a stop request waits for the current step's commit
NO_MODEL = "no-model"          # a line of the STOP file: no more model calls, not even for the handoff
POLL_S = 3
MAX_HANDOFF_BYTES = 100_000
PROMPT_HANDOFF_CHARS = 6000    # what the next worker's prompt carries (small models, small windows)
PROMPT_PROGRESS_CHARS = 3000
PROMPT_PROGRESS_SHORT = 1000   # when a model wrote the handoff

SECTIONS = ("Goal + done criteria", "Done", "In progress", "Next steps", "Decisions", "Dead ends",
            "Open questions")
TEMPLATE = """## Goal + done criteria
## Done            - what is finished, and where it is
## In progress     - what was half-done when work stopped
## Next steps      - in order, specific
## Decisions       - choices made, and why
## Dead ends       - what was tried and failed
## Open questions  - for the planner"""

STOP_REASONS = {
    "time": "the run reached 85% of its time budget",
    "tokens": "the run reached 85% of the job's token budget",
    "stop": "the city asked the worker to stop",
}
HEAD_MARK = re.compile(r"<!-- city-head: ([0-9a-f]{7,64}) -->")
SHA = re.compile(r"[0-9a-f]{40,64}")


# ---------- files a model may have tampered with ----------
#
# In the "container" sandbox the model can write in /logs too: never follow a
# symlink it planted there (to the worker's login, say), reading or writing.

def read_regular(path: Path, limit: int = MAX_HANDOFF_BYTES) -> str | None:
    """A regular file's text (at most limit bytes), never through a symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.read(fd, limit).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def write_fresh(path: Path, text: str) -> None:
    """Replace path with a new regular file (a symlink there is removed, not followed)."""
    try:
        if path.is_symlink() or path.exists():
            path.unlink()
    except OSError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


# ---------- git facts ----------

def head() -> str:
    return git("rev-parse", "HEAD", check=False).strip()


def valid_sha(value: str | None) -> bool:
    return bool(value) and SHA.fullmatch(value) is not None


def commits_between(old: str, new: str) -> list[tuple[str, str]]:
    """(sha, subject) of the commits in old..new, oldest first."""
    out = git("log", "--reverse", "--format=%H%x09%s", f"{old}..{new}", check=False)
    return [tuple(line.split("\t", 1)) for line in out.splitlines() if "\t" in line]   # type: ignore[misc]


def commit_files(sha: str, limit: int = 8) -> str:
    """'a.md +1 −0, b.py +3 −2' for one commit."""
    out = git("show", "--numstat", "--format=", "--no-renames", sha, check=False)
    parts = []
    for line in out.splitlines():
        cols = line.split("\t", 2)
        if len(cols) == 3:
            parts.append(f"{cols[2]} +{cols[0]} −{cols[1]}")
    more = f", and {len(parts) - limit} more" if len(parts) > limit else ""
    return ", ".join(parts[:limit]) + more if parts else "no file"


def dirty_files(limit: int = 20) -> list[str]:
    lines = [ln[3:] for ln in git("status", "--porcelain", check=False).splitlines() if len(ln) > 3]
    return lines[:limit]


# ---------- PROGRESS.md ----------

class ProgressLog:
    """Append-only, one short line per step; every write opens and closes the file."""

    def __init__(self, logs: Path | None = None):
        self.path = (logs or common.LOGS) / "PROGRESS.md"

    def _append(self, text: str) -> None:
        if self.path.is_symlink():                 # planted: drop it, keep the log a plain file
            self.path.unlink()
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o660)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(text)

    def runs(self) -> int:
        text = read_regular(self.path, 5_000_000) or ""
        return sum(1 for ln in text.splitlines() if ln.startswith("## Run "))

    def run_started(self, job: dict, worker: str, adapter: str, model: str, why: str, start: str) -> None:
        base = job.get("base_commit") or ""
        since = len(commits_between(base, start)) if valid_sha(base) and start else 0
        header = "" if self.path.exists() else f"# Progress: job {job['id']}, {job['title']}\n\nWritten by the city.\n"
        self._append(f"{header}\n## Run {self.runs() + 1} · {now()} UTC · {worker} ({adapter}, {model}) · {why}\n"
                     f"- start: {job['branch']} at {start[:10] or 'no commit'}"
                     f" ({since} commit{'s' if since != 1 else ''} since the base)\n")

    def step(self, text: str) -> None:
        self._append(f"- {now()[11:]} {' '.join(text.split())[:300]}\n")

    def run_ended(self, outcome: str, report: dict) -> None:
        bits = [outcome, f"{report.get('commits') or 0} commits since the base"]
        if report.get("tokens_used"):
            bits.append(f"{report['tokens_used']:,} tokens")
        if report.get("duration_s") is not None:
            bits.append(f"{report['duration_s']} s")
        self.step("end: " + " · ".join(bits))

    def tail(self, max_chars: int = PROMPT_PROGRESS_CHARS) -> str:
        text = read_regular(self.path, 5_000_000) or ""
        if len(text) <= max_chars:
            return text.strip()
        cut = text[-max_chars:]
        return "…\n" + cut[cut.find("\n") + 1:].strip()


# ---------- watching a run ----------

class TokenCount:
    """Adapters say how their CLI reports tokens. total stays 0 when it never does."""
    total = 0

    def feed(self, line: str) -> None:
        pass


class Watch:
    """Follows a CLI run: its output lines (tokens, commands), the branch's commits,
    the stop file and the budget. tick() names why the run must stop, once."""

    def __init__(self, budget_s: float, *, token_budget: int | None = None, plog: ProgressLog | None = None,
                 start: str = "", tokens: TokenCount | None = None, steps=None, clock=time.monotonic):
        self.clock = clock
        self.poll_s = POLL_S
        self.started = clock()
        self.budget_s = budget_s
        self.handoff_s = min(max(budget_s * (1 - RESERVE), MIN_HANDOFF_S), MAX_HANDOFF_S, budget_s / 2)
        self.reserve_at = budget_s - self.handoff_s
        self.token_budget = token_budget if isinstance(token_budget, int) and token_budget > 0 else None
        self.plog = plog
        self.tokens = tokens or TokenCount()
        self.steps = steps
        self.last_head = start
        self.stop_requested: str | None = None
        self.no_model = False
        self.stop_deadline = 0.0
        self.stop_reason: str | None = None

    def elapsed(self) -> float:
        return self.clock() - self.started

    def remaining(self) -> float:
        return self.budget_s - self.elapsed()

    def line(self, line: str) -> None:
        self.tokens.feed(line)
        if self.steps is not None and self.plog is not None:
            step = self.steps.feed(line)
            if step:
                self.plog.step(step)

    def check_commits(self) -> bool:
        """Log the commits made since the last look; True if there were any."""
        current = head()
        if not current or current == self.last_head:
            return False
        new = commits_between(self.last_head, current) if self.last_head else []
        for sha, subject in new[-20:]:
            if self.plog is not None:
                self.plog.step(f"commit {sha[:7]} {subject} ({commit_files(sha)})")
        self.last_head = current
        return True

    def tick(self) -> str | None:
        if self.stop_reason:
            return None
        committed = self.check_commits()
        stop_file = common.LOGS / STOP_FILE
        if self.stop_requested is None and (raw := read_regular(stop_file, 2000)) is not None:
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            why = " ".join(lines[0].split())[:200] if lines else "no reason given"
            self.stop_requested = why
            self.no_model = NO_MODEL in lines[1:]
            # No more model calls (a paid worker locked): stop now, the city writes the handoff.
            self.stop_deadline = self.clock() + (0 if self.no_model else STOP_GRACE_S)
            progress(f"stop requested ({why}): " + ("stopping now, no more model calls" if self.no_model
                                                    else "finishing the current step, then a handoff"))
            if self.plog is not None:
                self.plog.step(f"stop requested: {why}; " + ("no more model calls" if self.no_model
                                                             else "the worker finishes its current step"))
            committed = False                      # wait for the next commit, not one already made
        reason = None
        if self.stop_requested is not None and (committed or self.clock() >= self.stop_deadline):
            reason = "stop"
        elif self.elapsed() >= self.reserve_at:
            reason = "time"
        elif self.token_budget and self.tokens.total >= RESERVE * self.token_budget:
            reason = "tokens"
        if reason:
            self.stop_reason = reason
            progress(f"stopping the CLI: {STOP_REASONS[reason]}")
            if self.plog is not None:
                self.plog.step(f"stopping: {STOP_REASONS[reason]}")
        return reason


# ---------- HANDOFF.md ----------

def handoff_name(base: str | None) -> str:
    """HANDOFF.md, unless the project itself tracks a file by that name."""
    if valid_sha(base) and common.git_ok("cat-file", "-e", f"{base}:HANDOFF.md"):
        return "HANDOFF.city.md"
    return "HANDOFF.md"


def evict(job: dict) -> str | None:
    """Take the handoff file the model wrote out of the repository: the city keeps it
    in /logs, never on the branch. Returns its text (None if there is none)."""
    name = handoff_name(job.get("base_commit"))
    path = common.WORK / name
    text = read_regular(path)
    if path.is_symlink() or path.exists():
        try:
            path.unlink()
        except OSError:
            pass
    if git("ls-files", "--", name, check=False).strip():
        git("rm", "-q", "--cached", "--ignore-unmatch", "--", name, check=False)
    if common.git_ok("cat-file", "-e", f"HEAD:{name}"):         # the model committed it: take it off the branch
        git("commit", "-q", "-m", f"job {job['id']}: keep {name} out of the branch (the city keeps it in the"
            " job's logs)", "--", name, check=False)
        progress(f"took {name} off the branch: the city keeps handoffs in the job's logs")
    return text


def looks_complete(text: str | None) -> bool:
    """A model's handoff counts if it has most of the template's sections."""
    if not text or len(text.strip()) < 80:
        return False
    found = sum(1 for s in SECTIONS if re.search(rf"^#+\s*{re.escape(s)}\b", text, re.I | re.M))
    return found >= 4


def city_section(job: dict, why: str, worker: str, model: str) -> str:
    current = head()
    base = job.get("base_commit") or ""
    lines = ["## State at the handoff (checked by the city)",
             f"- When: {now()} UTC. Why: {why}.",
             f"- Worker: {worker} ({model}).",
             f"- Branch: `{job['branch']}`, head {current[:10] or 'none'}."]
    if valid_sha(base) and current:
        commits = commits_between(base, current)
        lines.append(f"- {len(commits)} commit{'s' if len(commits) != 1 else ''} since the base {base[:10]}:")
        lines += [f"  - {sha[:7]} {subject}" for sha, subject in commits[-30:]]
        stat = git("diff", "--stat=100", "--no-renames", base, current, check=False).strip().splitlines()
        if stat:
            lines.append("- Files changed since the base: " + stat[-1].strip())
    dirty = dirty_files()
    lines.append("- Uncommitted changes: " + (", ".join(dirty) if dirty else "none (all work is committed)."))
    lines.append("- The city's progress log of every run: PROGRESS.md in the job's logs.")
    lines.append(f"<!-- city-head: {current} -->")
    return "\n".join(lines)


def mechanical(job: dict, why: str, last_words: str) -> str:
    """The handoff the city writes alone, from git and the progress log: no token."""
    base = job.get("base_commit") or ""
    current = head()
    commits = commits_between(base, current) if valid_sha(base) and current else []
    done = "\n".join(f"- {sha[:7]} {subject} ({commit_files(sha)})" for sha, subject in commits[-30:]) \
        or "- No commit on the branch yet."
    words = "\n".join(f"> {ln}" for ln in last_words.strip().splitlines()[-15:]) if last_words.strip() else ""
    criteria = (job.get("done_criteria") or "").strip() or "(none given)"
    return "\n".join([
        f"# Handoff: job {job['id']}, {job['title']}",
        "",
        f"_Written by the city, not by a model ({why}): the facts below come from git and the progress log._",
        "",
        "## Goal + done criteria",
        job["goal"].strip(),
        "",
        "Done when: " + criteria,
        "",
        "## Done",
        "The commits on the job's branch:",
        done,
        "",
        "## In progress",
        "Unknown: no model described it. Uncommitted changes at the stop were committed by the city.",
        "",
        "## Next steps",
        "1. Compare the done criteria with the commits above and the files.",
        "2. Do what is still missing, one step and one commit at a time.",
        *(["", "The previous worker's last words:", words] if words else []),
        "",
        "## Decisions",
        "None recorded.",
        "",
        "## Dead ends",
        "None recorded: see the progress log.",
        "",
        "## Open questions",
        "None recorded.",
    ])


def finalize(job: dict, model_text: str | None, why: str, worker: str, model: str, last_words: str = "") -> tuple[str, str]:
    """Write /logs/HANDOFF.md: the model's text when it is usable, the city's
    otherwise; both end with the city's facts. Returns (text, written by)."""
    if looks_complete(model_text):
        body, by = model_text.strip(), "model"
    else:
        if model_text:
            progress("the model's handoff is incomplete: the city writes its own")
        body, by = mechanical(job, why, last_words), "city"
    text = body + "\n\n" + city_section(job, why, worker, model) + "\n"
    write_fresh(common.LOGS / "HANDOFF.md", text)
    progress(f"HANDOFF.md written by the {by}")
    return text, by


def handoff_prompt(job: dict, why: str, plog: ProgressLog) -> str:
    base = job.get("base_commit") or ""
    log_cmd = f"git log --stat {base[:12]}..HEAD" if valid_sha(base) else "git log --stat"
    name = handoff_name(base)
    parts = [
        f"# Job {job['id']}: {job['title']}: write the handoff",
        "",
        f"You have been working on this job and must stop now: {why}. Your work so far is committed on the"
        " branch. Another worker, maybe another model, will continue it from your handoff.",
        "",
        f"Write the file {name} in the repository root, with exactly these sections:",
        "",
        TEMPLATE,
        "",
        f"Keep it short and factual. Check `{log_cmd}`, `git status` and the files: write only what they"
        " and your own work show. Do not change any other file, and do not commit.",
        "",
        "## The job",
        job["goal"].strip(),
    ]
    if (job.get("done_criteria") or "").strip():
        parts += ["", "Done when: " + job["done_criteria"].strip()]
    tail = plog.tail()
    if tail:
        parts += ["", "## The city's progress log of this job", tail]
    return "\n".join(parts) + "\n"


# ---------- the pickup check ----------

def _short(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    keep_end = min(1500, limit // 3)              # the city's facts are at the end
    return text[: limit - keep_end].rstrip() + "\n…\n" + text[-keep_end:].lstrip()


def pickup(job: dict) -> dict:
    """What the next worker gets: the latest handoff, the progress log's end, and the
    city's check of the handoff against the repository."""
    notes = []
    text = (read_regular(common.LOGS / "HANDOFF.md") or "").strip()
    current = head()
    m = HEAD_MARK.search(text) if text else None
    if m and current:
        named = m[1]
        if current.startswith(named) or named.startswith(current):
            notes.append(f"The branch is still at the commit the handoff names ({named[:10]}).")
        elif common.git_ok("merge-base", "--is-ancestor", named, current):
            newer = commits_between(named, current)
            listed = "; ".join(f"{sha[:7]} {subject}" for sha, subject in newer[-10:])
            notes.append(f"The branch has {len(newer)} commit{'s' if len(newer) != 1 else ''} made after the"
                         f" handoff was written: {listed}. Check them before you trust the handoff.")
        else:
            notes.append(f"The branch no longer contains the commit the handoff names ({named[:10]}): trust the"
                         " repository over the handoff.")
    elif text:
        notes.append("The handoff names no commit: check it against `git log`.")
    dirty = dirty_files()
    if dirty:
        notes.append("Uncommitted changes were found at the start (the earlier run was stopped): "
                     + ", ".join(dirty) + ". Check them before you continue.")
    # A model's handoff says what the log would: keep the log short (small models read
    # slowly on a CPU); the city's handoff has no story, so the log says more.
    by_model = bool(text) and "_Written by the city, not by a model" not in text
    return {"handoff": _short(text, PROMPT_HANDOFF_CHARS) if text else "",
            "progress": ProgressLog().tail(PROMPT_PROGRESS_SHORT if by_model else PROMPT_PROGRESS_CHARS),
            "notes": notes}
