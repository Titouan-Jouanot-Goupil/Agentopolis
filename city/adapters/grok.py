"""The grok adapter: Grok CLI (Grok Build by xAI, the former Cursor CLI) on the free plan.

Never an API key: the adapter drops XAI_API_KEY, GROK_API_KEY, CURSOR_API_KEY and AWS
credentials (the CLI's `bedrock` mode runs models on an AWS account) from the CLI's
environment, and __main__ refuses to start when one is set.

The login lives in the worker's own Docker volume, mounted at $CITY_LOGIN_DIR and used
as the CLI's HOME: the CLI keeps it in ~/.grok/auth.json (a plain JSON file).

Sign-in (`login`): `grok login --device-auth` prints a cursor.com link. On 2026-12-14
approving that link from another machine did not finish the sign-in (the page showed the
install command). The fallback documented in docs/WORKERS.md: sign in with the Grok CLI
on your own computer, then copy its ~/.grok/auth.json into the worker's volume.

Quota: the free plan has a monthly allowance. `grok usage` prints "Plan: Free",
"Usage: 10%" and "Next reset: January 14, 22:48": after a failed run the adapter asks
it, and 100% used is a quota stop until that reset.

The job container is the sandbox, so the CLI runs with --always-approve.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from city.adapters import cli_base as base
from city.adapters.cli_base import home, model_args
from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming,
                                 unreachable_fields)

DEFAULT_MODEL = "grok default"
GROK = base.command("grok", "CITY_GROK_BIN")

USAGE_RE = re.compile(r"Usage:\s*(\d{1,3})%")
PLAN_RE = re.compile(r"Plan:\s*(\S+)")
RESET_RE = re.compile(r"Next reset:\s*([A-Z][a-z]+ \d{1,2}),?\s*(\d{1,2}:\d\d)")
QUOTA_HIT_RE = re.compile(r"(usage limit (reached|exceeded)|out of (credits|usage)|plan limit|monthly limit"
                          r"|quota (exceeded|reached))", re.I)
QUOTA_RE = re.compile(r"(quota|rate limit|429|too many requests|limit reached|usage limit)", re.I)


def grok_env() -> dict:
    return base.clean_env("grok", HOME=str(home()))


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
                           " from a computer where the Grok CLI is signed in (see docs/WORKERS.md)")


def base_cmd(prompt: str) -> list[str]:
    # The job container is the sandbox: read-only, no capabilities, only the job's folders.
    return [*GROK, "-p", base.prompt_text(prompt), "--always-approve", "--output-format", "json", *model_args()]


def parse_result(lines: list[str]) -> dict:
    """The JSON object --output-format json prints last (pretty-printed over several lines)."""
    return base.json_result(lines, lambda data: "result" in data)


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
    return base.ask_usage([*GROK, "usage"], env, parse_usage)


def failed(code: int, result: dict) -> bool:
    return code != 0 or not result or result.get("is_error") is True


def quota_check(lines: list[str], code: int, result: dict, env: dict) -> dict:
    if not failed(code, result):
        return {}
    fields = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code or 1)
    left = usage(env)
    if not left:
        return fields
    return base.with_usage(fields, left[0] >= 100, left[2], "monthly usage of the free plan used up (100%)")


def finish(code: int, lines: list[str], env: dict) -> tuple[int, dict]:
    result = parse_result(lines)
    extra = base.report_fields(DEFAULT_MODEL, str(result.get("result") or ""),
                               (result.get("usage") or {}).get("total_tokens"))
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


def test() -> dict:
    env = grok_env()
    require_login()

    def attempt(question, scratch):
        code, lines = base.quiet_run(base_cmd(question), env, scratch)
        code, extra = finish(code, lines, env)
        return code, lines, extra

    def details():
        left = usage(env)
        if not left:
            return {}
        out = {"plan_usage": f"{left[1] or '?'} plan, {left[0]}% used" + (f" (resets {left[2]})" if left[2] else "")}
        if left[1] and left[1].lower() != "free":
            out["warning"] = f"this account is on the {left[1]} plan, not Free"
        return out

    return base.shell_test("grok", "Grok account", attempt, details=details,
                           limit="the free plan's monthly usage is used up")


def login() -> dict:
    """Device sign-in: prints a cursor.com link to approve in a browser signed in to the account."""
    env = grok_env()
    if signed_in(home()):
        return base.already_signed_in()
    print("Starting the Grok sign-in. Open the link below in a browser where you are signed in to your"
          " Grok/Cursor account, and approve. If the page only shows the install command, use the fallback"
          " in docs/WORKERS.md (copy ~/.grok/auth.json from your own computer).", flush=True)
    code, lines = run_streaming([*GROK, "login", "--device-auth"], env, base.SIGNIN_SECONDS, cwd=str(home()))
    return base.signed_in_result(signed_in(home()), code, f". {base.end_of(lines, 3, 300)}")
