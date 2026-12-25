"""The antigravity adapter: Google Antigravity CLI signed in with a free Google account.

Never an API key: the adapter drops GEMINI_API_KEY, GOOGLE_API_KEY and
GOOGLE_APPLICATION_CREDENTIALS from the CLI's environment (and __main__ refuses
to start when one is set), and checks `antigravity login --status` before every run.

The login lives in the worker's own Docker volume, mounted at $CITY_LOGIN_DIR and
used as the CLI's HOME: the CLI keeps its Google token in a plain file,
~/.gemini/antigravity-cli/antigravity-oauth-token, with no system keyring.

Sign-in (`login`): `antigravity login --no-browser` prints a Google link and waits
for the authorization code on stdin. The admin opens the link, then pastes the code
on the Workers page; the dispatcher writes it to CODE_FILE in the running login
container, and this adapter types it into the CLI.

Quota: the free plan has a weekly limit. `antigravity usage` prints
"Gemini Models<TAB>Weekly Limit Remaining<TAB>0%<TAB>2026-12-19T20:07:54Z": after a
failed run the adapter asks it, and 0% is a quota stop with that reset time.

The job container is the sandbox (read-only, no capabilities, only the job's
folders), so the CLI runs with --dangerously-skip-permissions.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time

from city.adapters import cli_base as base
from city.adapters.cli_base import CODE_FILE, home, model_args, prompt_args
from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming,
                                 unreachable_fields)

DEFAULT_MODEL = "antigravity default"
AGY = base.command("antigravity", "CITY_ANTIGRAVITY_BIN")

USAGE_RE = re.compile(r"Remaining\s+(\d{1,3})%\s+(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")
QUOTA_HIT_RE = re.compile(r"(weekly limit|quota (has been )?(exceeded|exhausted|reached)|RESOURCE_EXHAUSTED)", re.I)
QUOTA_RE = re.compile(r"(quota|rate limit|429|too many requests|limit reached)", re.I)


def agy_env() -> dict:
    return base.clean_env("antigravity", HOME=str(home()))


def login_status(env: dict) -> tuple[bool, str]:
    code, text = base.ask([*AGY, "login", "--status"], env)
    return code == 0 and "Signed in" in text, " ".join(text.split())


def require_login(env: dict) -> None:
    ok, status = login_status(env)
    if not ok:
        raise AdapterError("Antigravity is not signed in: press Log in on the Workers page"
                           f" ({status[:200] or 'no status'})")


def base_cmd(prompt: str, timeout: float) -> list[str]:
    return [*AGY, *base.files_args(), *prompt_args(prompt), "--dangerously-skip-permissions", "--output-format", "json",
            "--print-timeout", f"{max(60, int(timeout))}s", *model_args()]


def parse_result(lines: list[str]) -> dict:
    """The JSON object the CLI prints last in --output-format json."""
    return base.json_result(lines, lambda data: "status" in data)


def parse_usage(text: str) -> tuple[int, str] | None:
    m = USAGE_RE.search(text)
    return (int(m[1]), m[2]) if m else None


def usage(env: dict) -> tuple[int, str] | None:
    return base.ask_usage([*AGY, "usage"], env, parse_usage)


def quota_check(lines: list[str], code: int, result: dict, env: dict) -> dict:
    """Report fields of a quota stop: the CLI's own words, or `usage` showing 0% left."""
    if code == 0 and result.get("status") == "SUCCESS":
        return {}
    fields = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)
    left = usage(env)
    if not left:
        return fields
    return base.with_usage(fields, left[0] == 0, left[1].replace("Z", "+00:00"),
                           f"weekly limit used up (resets {left[1]})")


def finish(code: int, lines: list[str], env: dict) -> tuple[int, dict]:
    result = parse_result(lines)
    if code == 0 and result.get("status") not in (None, "SUCCESS"):
        code = 1
    extra = base.report_fields(DEFAULT_MODEL, str(result.get("response") or ""),
                               (result.get("usage") or {}).get("total_tokens"))
    quota = quota_check(lines, code, result, env)
    if quota:
        extra.update(quota, error="Antigravity stopped: weekly limit of the free Google plan (see the log)")
    elif lost := unreachable_fields(lines, code):
        extra.update(lost)
    return code, extra


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = agy_env()
    require_login(env)
    progress("running antigravity (headless)")
    code, lines = run_streaming(base_cmd(build_prompt(job), timeout), env, timeout, watch=watch)
    code, extra = finish(code, lines, env)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    """Ask the CLI for the handoff file, in a new conversation that reads the branch
    and the progress log in the prompt."""
    env = agy_env()
    progress(f"running antigravity for {name}")
    code, lines = run_streaming(base_cmd(prompt, timeout), env, timeout)
    return code, lines, quota_check(lines, code, parse_result(lines), env)


def test() -> dict:
    env = agy_env()
    require_login(env)

    def attempt(question, scratch):
        code, lines = base.quiet_run(base_cmd(question, 300), env, scratch)
        code, extra = finish(code, lines, env)
        return code, lines, extra

    def details():
        left = usage(env)
        return {"weekly_left": f"{left[0]}% (resets {left[1]})"} if left else {}

    return base.shell_test("antigravity", "Google account", attempt, details=details,
                           limit="weekly limit of the free Google plan is used up")


def login(wait_seconds: float = 840, poll: float = 1.0) -> dict:
    """Google sign-in: print the link, wait for the code the admin pastes on the
    Workers page (written to CODE_FILE by the dispatcher), type it into the CLI."""
    env = agy_env()
    ok, status = login_status(env)
    if ok:
        return base.already_signed_in(f" ({status[:120]})")
    base.forget_code(CODE_FILE)
    print("Starting the Google sign-in. Open the link below, sign in with the Google account made for the"
          " city, then paste the authorization code into the box on this page.", flush=True)
    proc = subprocess.Popen([*AGY, "login", "--no-browser"], env=env, cwd=str(home()), stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdin is not None and proc.stdout is not None
    output: list[str] = []

    def pump() -> None:        # the CLI's prompt has no newline: read raw chunks, not lines
        fd = proc.stdout.fileno()
        while chunk := os.read(fd, 4096):
            text = chunk.decode("utf-8", "replace")
            output.append(text)
            print(text, end="", flush=True)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    deadline = time.monotonic() + wait_seconds
    sent = False
    while proc.poll() is None and time.monotonic() < deadline:
        if not sent and (code := base.pasted_code(CODE_FILE)):
            proc.stdin.write((code + "\n").encode())
            proc.stdin.flush()
            sent = True
            print("\nCode received, checking it...", flush=True)
        time.sleep(poll)
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    reader.join(timeout=5)
    ok, status = login_status(env)
    hint = "no code was pasted in time" if not sent else " ".join("".join(output).split())[-300:]
    return base.signed_in_result(ok, proc.returncode, f" ({status[:120]}): {hint}")
