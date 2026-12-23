"""Small pure pieces the dispatcher's modules share: output lines, results of the short-lived
containers, and files shared with job containers (never through a symlink a job planted)."""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
from pathlib import Path

from city.adapters.common import strip_ansi
from city.dispatcher.quota import parse_utc

LOG_TAIL_LINES = 200
_SECRET_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]*)?|\b(sk|rk)-[A-Za-z0-9_-]{16,}")


def slugify(text: str, limit: int = 30) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].strip("-") or "job"


def job_branch(job: dict) -> str:
    return job.get("branch") or f"job/{job['id']}-{slugify(job['title'])}"


def mem_available_mb(meminfo: str = "/proc/meminfo") -> int | None:
    try:
        for line in Path(meminfo).read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def tail_lines(text: str, n: int = LOG_TAIL_LINES, max_chars: int = 40_000) -> str:
    lines = strip_ansi(text.replace("\r\n", "\n").replace("\r", "\n")).splitlines()
    return "\n".join(lines[-n:])[-max_chars:]


def parse_task_output(stdout: str, what: str = "the git container") -> tuple[bool, dict | None, str | None]:
    for line in reversed(stdout.splitlines()):
        if line.startswith("CITY-RESULT "):
            try:
                result = json.loads(line[len("CITY-RESULT "):])
            except ValueError:
                return False, None, "unreadable result"
            return (True, result, None) if isinstance(result, dict) else (False, None, "unreadable result")
        if line.startswith("CITY-ERROR "):
            return False, None, line[len("CITY-ERROR "):][:2000]
    return False, None, f"{what} gave no result"


def redact(text: str) -> str:
    """Login and test output is shown on the website: hide anything shaped like a token."""
    return _SECRET_RE.sub("[hidden]", text)


def reported_cost(data: dict | None) -> float | None:
    """The cost an adapter reported, in EUR, if it is a plain number."""
    value = (data or {}).get("cost_eur")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1_000_000:
        return float(value)
    return None


def write_file_safely(directory: Path, name: str, data: bytes) -> None:
    """Write directory/name without following a symlink a job may have planted."""
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        tmp = f".{name}.{secrets.token_hex(6)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=dfd)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    finally:
        os.close(dfd)


def remove_file_safely(directory: Path, name: str) -> None:
    """Remove directory/name (a planted symlink is removed itself, never its target)."""
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass
    finally:
        os.close(dfd)


def read_file_safely(directory: Path, name: str, max_bytes: int) -> bytes | None:
    """A regular file only, no symlink, at most max_bytes; None if absent or refused."""
    try:
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        os.close(dfd)
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, max_bytes + 1)
        return None if len(data) > max_bytes else data
    finally:
        os.close(fd)
        os.close(dfd)
REPORT_TEXT_KEYS = ("outcome", "summary", "tests", "confidence", "model", "adapter", "worker", "error", "handoff")
REPORT_CHOICES = {"handoff_reason": ("time", "tokens", "stop"), "handoff_by": ("model", "city")}


def clean_report(raw: bytes | None) -> dict | None:
    """The report a job wrote is untrusted: keep known keys, bounded sizes."""
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return {"outcome": "error", "error": "report.json is not valid JSON"}
    if not isinstance(data, dict):
        return {"outcome": "error", "error": "report.json is not an object"}
    out: dict = {}
    for k in REPORT_TEXT_KEYS:
        if isinstance(data.get(k), (str, int, float)):
            out[k] = str(data[k])[:20_000]
    for k in ("exit_code", "duration_s", "commits", "run_commits", "cost_eur", "tokens_used"):
        if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool):
            out[k] = data[k]
    for k, choices in REPORT_CHOICES.items():
        if data.get(k) in choices:
            out[k] = data[k]
    if isinstance(data.get("questions"), list):
        out["questions"] = [str(q)[:1000] for q in data["questions"][:20]]
    if data.get("quota") is True:
        out["quota"] = True
        reset = parse_utc(data.get("resets_at"))
        out["resets_at"] = reset.isoformat(timespec="seconds") if reset else None
        if isinstance(data.get("quota_message"), str):
            out["quota_message"] = data["quota_message"][:500]
    if data.get("unreachable") is True:
        out["unreachable"] = True
        if isinstance(data.get("unreachable_message"), str):
            out["unreachable_message"] = data["unreachable_message"][:300]
    return out
