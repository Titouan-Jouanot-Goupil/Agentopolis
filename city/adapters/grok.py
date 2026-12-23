"""The grok adapter: Grok CLI (Grok Build by xAI, the former Cursor CLI) on the free plan.

Never an API key: the adapter drops XAI_API_KEY, GROK_API_KEY, CURSOR_API_KEY and AWS
credentials (the CLI's `bedrock` mode runs models on an AWS account) from the CLI's
environment, and __main__ refuses to start when one is set.

The login lives in the worker's own Docker volume, mounted at $CITY_LOGIN_DIR and used
as the CLI's HOME: the CLI keeps it in ~/.grok/auth.json (a plain JSON file).

Sign-in (`login`): `grok login --device-auth` prints a cursor.com link. On 2026-12-14
approving that link from another machine did not finish the sign-in (the page showed the
install command). The fallback documented in README-LARGE.md: sign in with the Grok CLI
on your own computer, then copy its ~/.grok/auth.json into the worker's volume.

Quota: the free plan has a monthly allowance. `grok usage` prints "Plan: Free",
"Usage: 10%" and "Next reset: January 14, 22:48": after a failed run the adapter asks
it, and 100% used is a quota stop until that reset.

The job container is the sandbox, so the CLI runs with --always-approve.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming, strip_ansi,
                                 unreachable_fields)

DEFAULT_MODEL = "grok default"
GROK = shlex.split(os.environ.get("CITY_GROK_BIN") or shutil.which("grok") or "/usr/local/bin/grok")
PAID_ENV = ("XAI_API_KEY", "GROK_API_KEY", "CURSOR_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_BEARER_TOKEN_BEDROCK")
MAX_ARG_PROMPT = 100_000

USAGE_RE = re.compile(r"Usage:\s*(\d{1,3})%")
PLAN_RE = re.compile(r"Plan:\s*(\S+)")
RESET_RE = re.compile(r"Next reset:\s*([A-Z][a-z]+ \d{1,2}),?\s*(\d{1,2}:\d\d)")
QUOTA_HIT_RE = re.compile(r"(usage limit (reached|exceeded)|out of (credits|usage)|plan limit|monthly limit"
                          r"|quota (exceeded|reached))", re.I)
QUOTA_RE = re.compile(r"(quota|rate limit|429|too many requests|limit reached|usage limit)", re.I)


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def grok_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in PAID_ENV}
    env.update({"HOME": str(home()), "NO_COLOR": "1"})
    return env


def signed_in(h: Path) -> bool:
    try:
        data = json.loads((h / ".grok" / "auth.json").read_text())
    except (OSError, ValueError):
        return False
    session = data.get("cursor::session") if isinstance(data, dict) else None
    return isinstance(session, dict) and bool(session.get("key") or session.get("refresh_token"))


def require_login() -> None:
    if not signed_in(home()):
        raise AdapterError("Grok is not signed in: press Log in on the Workers page, or copy ~/.grok/auth.json"
                           " from a computer where the Grok CLI is signed in (see README-LARGE.md)")


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


def prompt_args(prompt: str, scratch: str = "/tmp") -> list[str]:
    if len(prompt.encode()) <= MAX_ARG_PROMPT:
        return ["-p", prompt]
    path = Path(scratch) / "city-prompt.md"
    path.write_text(prompt, encoding="utf-8")
    return ["-p", f"Your full task is in the file {path}. Read it completely, then do it."]


def base_cmd(prompt: str) -> list[str]:
    # The job container is the sandbox: read-only, no capabilities, only the job's folders.
    return [*GROK, *prompt_args(prompt), "--always-approve", "--output-format", "json", *model_args()]


def parse_result(lines: list[str]) -> dict:
    """The JSON object --output-format json prints last (pretty-printed over several lines)."""
    starts = [i for i, ln in enumerate(lines) if ln.startswith("{")]
    for i in reversed(starts):
        try:
            data, _ = json.JSONDecoder().raw_decode("\n".join(lines[i:]))     # a warning may follow it
        except ValueError:
            continue
        if isinstance(data, dict) and "result" in data:
            return data
    return {}


def parse_usage(text: str, now: datetime | None = None) -> tuple[int, str | None, str | None] | None:
    m = USAGE_RE.search(text)
    if not m:
        return None
    plan = PLAN_RE.search(text)
    reset = RESET_RE.search(text)
    resets_at = None
    if reset:
        now = now or datetime.now(UTC)
        try:
            when = datetime.strptime(f"{reset[1]} {now.year} {reset[2]}", "%B %d %Y %H:%M").replace(tzinfo=UTC)
            if when < now:
                when = when.replace(year=now.year + 1)
            resets_at = when.isoformat(timespec="seconds")
        except ValueError:
            resets_at = None
    return int(m[1]), (plan[1] if plan else None), resets_at


def usage(env: dict) -> tuple[int, str | None, str | None] | None:
    try:
        p = subprocess.run([*GROK, "usage"], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL, cwd=tempfile.gettempdir())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_usage(strip_ansi(p.stdout + "\n" + p.stderr))


def failed(code: int, result: dict) -> bool:
    return code != 0 or not result or result.get("is_error") is True


def quota_check(lines: list[str], code: int, result: dict, env: dict) -> dict:
    if not failed(code, result):
        return {}
    fields = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code or 1)
    left = usage(env)
    if left and left[0] >= 100:
        fields = {"quota": True, "resets_at": left[2],
                  "quota_message": fields.get("quota_message") or "monthly usage of the free plan used up (100%)"}
    elif fields and left and left[2] and not fields.get("resets_at"):
        fields["resets_at"] = left[2]
    return fields


def finish(code: int, lines: list[str], env: dict) -> tuple[int, dict]:
    result = parse_result(lines)
    extra: dict = {"model": os.environ.get("CITY_MODEL") or DEFAULT_MODEL}
    answer = str(result.get("result") or "").strip()
    if answer:
        extra["summary"] = answer[-8000:]
    tokens = (result.get("usage") or {}).get("total_tokens")
    if isinstance(tokens, int) and tokens >= 0:
        extra["tokens_used"] = tokens
    quota = quota_check(lines, code, result, env)
    if quota:
        extra.update(quota, error="Grok stopped: monthly usage of the free plan (see the log)")
        return code or 1, extra
    if lost := unreachable_fields(lines, code):
        extra.update(lost)
    elif result.get("is_error") is True and code == 0:
        denied = [ln for ln in lines if ln.startswith("permission required")]
        extra["error"] = "Grok ended with an error" + (f": {denied[-1][:300]}" if denied else "")
        return 1, extra
    return code, extra


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = grok_env()
    require_login()
    progress("running grok -p (headless)")
    code, lines = run_streaming(base_cmd(build_prompt(job)), env, timeout, watch=watch)
    code, extra = finish(code, lines, env)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    env = grok_env()
    progress(f"running grok -p for {name}")
    code, lines = run_streaming(base_cmd(prompt), env, timeout)
    return code, lines, quota_check(lines, code, parse_result(lines), env)


TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")


def test() -> dict:
    """One short task that needs the shell tool: the answer is a random code only the file holds."""
    env = grok_env()
    require_login()
    scratch = tempfile.mkdtemp(prefix="city-test-")
    code_word = f"city-{secrets.token_hex(4)}"
    Path(scratch, TEST_FILE).write_text(code_word + "\n")
    started = time.monotonic()
    code, lines = run_streaming(base_cmd(TEST_QUESTION), env, 300, cwd=scratch, echo=lambda *a, **k: None)
    code, extra = finish(code, lines, env)
    answer = " ".join(str(extra.get("summary") or "").split())[:200]
    out: dict = {"model": extra["model"], "answer": answer, "answer_seconds": round(time.monotonic() - started),
                 "login": "Grok account", "question": "read a random code from a file with a shell command"}
    left = usage(env)
    if left:
        out["plan_usage"] = f"{left[1] or '?'} plan, {left[0]}% used" + (f" (resets {left[2]})" if left[2] else "")
        if left[1] and left[1].lower() != "free":
            out["warning"] = f"this account is on the {left[1]} plan, not Free"
    if extra.get("quota"):
        return {**out, "ok": False, "quota": True, "resets_at": extra.get("resets_at"),
                "error": "the free plan's monthly usage is used up"}
    if code != 0:
        return {**out, "ok": False, "error": extra.get("error") or f"grok exited with code {code}"}
    out["ok"] = code_word in answer
    if not out["ok"]:
        out["error"] = f"Grok answered {answer!r} instead of the code in {TEST_FILE}: commands do not work"
    return out


def login() -> dict:
    """Device sign-in: prints a cursor.com link to approve in a browser signed in to the account."""
    env = grok_env()
    if signed_in(home()):
        print("Already signed in. To use another account, press Log out first.", flush=True)
        return {"ok": True, "logged_in": True, "already": True}
    print("Starting the Grok sign-in. Open the link below in a browser where you are signed in to your"
          " Grok/Cursor account, and approve. If the page only shows the install command, use the fallback"
          " in README-LARGE.md (copy ~/.grok/auth.json from your own computer).", flush=True)
    code, lines = run_streaming([*GROK, "login", "--device-auth"], env, 840, cwd=str(home()))
    ok = signed_in(home())
    result = {"ok": ok, "logged_in": ok, "exit_code": code}
    if not ok:
        hint = " ".join(" ".join(lines[-3:]).split())[:300]
        result["error"] = f"not signed in. {hint}".strip()
    return result
