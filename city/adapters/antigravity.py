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

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming,
                                 unreachable_fields)

DEFAULT_MODEL = "antigravity default"
AGY = shlex.split(os.environ.get("CITY_ANTIGRAVITY_BIN") or shutil.which("antigravity")
                  or "/usr/local/bin/antigravity")
PAID_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI")
CODE_FILE = Path(os.environ.get("CITY_SIGNIN_CODE_FILE") or "/tmp/signin-code")
# The CLI passes the prompt as one argument: Linux caps one argument at 128 KiB.
MAX_ARG_PROMPT = 100_000

USAGE_RE = re.compile(r"Remaining\s+(\d{1,3})%\s+(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")
QUOTA_HIT_RE = re.compile(r"(weekly limit|quota (has been )?(exceeded|exhausted|reached)|RESOURCE_EXHAUSTED)", re.I)
QUOTA_RE = re.compile(r"(quota|rate limit|429|too many requests|limit reached)", re.I)
SIGNED_IN_RE = re.compile(r"^Signed in as ", re.M)


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def agy_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in PAID_ENV}
    env.update({"HOME": str(home()), "NO_COLOR": "1"})
    return env


def login_status(env: dict) -> tuple[bool, str]:
    try:
        p = subprocess.run([*AGY, "login", "--status"], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AdapterError(f"antigravity does not start: {exc}") from None
    text = " ".join((p.stdout + " " + p.stderr).split())
    return p.returncode == 0 and "Signed in" in text, text


def require_login(env: dict) -> None:
    ok, status = login_status(env)
    if not ok:
        raise AdapterError("Antigravity is not signed in: press Log in on the Workers page"
                           f" ({status[:200] or 'no status'})")


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


def prompt_args(prompt: str, scratch: str = "/tmp") -> list[str]:
    """The prompt as one argument, or, when too long, a file the CLI may read."""
    if len(prompt.encode()) <= MAX_ARG_PROMPT:
        return ["-p", prompt]
    path = Path(scratch) / "city-prompt.md"
    path.write_text(prompt, encoding="utf-8")
    return ["--add-dir", scratch, "-p", f"Your full task is in the file {path}. Read it completely, then do it."]


def base_cmd(prompt: str, timeout: float) -> list[str]:
    return [*AGY, *prompt_args(prompt), "--dangerously-skip-permissions", "--output-format", "json",
            "--print-timeout", f"{max(60, int(timeout))}s", *model_args()]


def parse_result(lines: list[str]) -> dict:
    """The JSON object the CLI prints last in --output-format json."""
    for line in reversed(lines):
        text = line.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if isinstance(data, dict) and "status" in data:
                return data
    return {}


def parse_usage(text: str) -> tuple[int, str] | None:
    m = USAGE_RE.search(text)
    return (int(m[1]), m[2]) if m else None


def usage(env: dict) -> tuple[int, str] | None:
    try:
        p = subprocess.run([*AGY, "usage"], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_usage(p.stdout + "\n" + p.stderr)


def quota_check(lines: list[str], code: int, result: dict, env: dict) -> dict:
    """Report fields of a quota stop: the CLI's own words, or `usage` showing 0% left."""
    if code == 0 and result.get("status") == "SUCCESS":
        return {}
    fields = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)
    left = usage(env)
    if left and left[0] == 0:
        fields = {"quota": True, "resets_at": left[1].replace("Z", "+00:00"),
                  "quota_message": fields.get("quota_message") or f"weekly limit used up (resets {left[1]})"}
    elif fields and left and not fields.get("resets_at"):
        fields["resets_at"] = left[1].replace("Z", "+00:00")
    return fields


def finish(code: int, lines: list[str], env: dict) -> tuple[dict, dict]:
    result = parse_result(lines)
    extra: dict = {"model": os.environ.get("CITY_MODEL") or DEFAULT_MODEL}
    answer = str(result.get("response") or "").strip()
    if answer:
        extra["summary"] = answer[-8000:]
    tokens = (result.get("usage") or {}).get("total_tokens")
    if isinstance(tokens, int) and tokens >= 0:
        extra["tokens_used"] = tokens
    quota = quota_check(lines, code, result, env)
    if quota:
        extra.update(quota, error="Antigravity stopped: weekly limit of the free Google plan (see the log)")
    elif lost := unreachable_fields(lines, code):
        extra.update(lost)
    elif code == 0 and result and result.get("status") != "SUCCESS":
        extra["error"] = f"Antigravity ended with status {result.get('status')!r}"
    return result, extra


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = agy_env()
    require_login(env)
    progress("running antigravity (headless)")
    code, lines = run_streaming(base_cmd(build_prompt(job), timeout), env, timeout, watch=watch)
    if code == 0 and parse_result(lines).get("status") not in (None, "SUCCESS"):
        code = 1
    _, extra = finish(code, lines, env)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    """Ask the CLI for the handoff file, in a new conversation that reads the branch
    and the progress log in the prompt."""
    env = agy_env()
    progress(f"running antigravity for {name}")
    code, lines = run_streaming(base_cmd(prompt, timeout), env, timeout)
    return code, lines, quota_check(lines, code, parse_result(lines), env)


TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")


def test() -> dict:
    """One short task that needs the CLI's command tool: the answer is a random code
    only the file holds, so a plain question cannot pass it."""
    env = agy_env()
    require_login(env)
    scratch = tempfile.mkdtemp(prefix="city-test-")
    code_word = f"city-{secrets.token_hex(4)}"
    Path(scratch, TEST_FILE).write_text(code_word + "\n")
    started = time.monotonic()
    code, lines = run_streaming(base_cmd(TEST_QUESTION, 300), env, 300, cwd=scratch, echo=lambda *a, **k: None)
    result, extra = finish(code, lines, env)
    answer = " ".join(str(result.get("response") or "").split())[:200]
    out: dict = {"model": extra["model"], "answer": answer, "answer_seconds": round(time.monotonic() - started),
                 "login": "Google account", "question": "read a random code from a file with a shell command"}
    left = usage(env)
    if left:
        out["weekly_left"] = f"{left[0]}% (resets {left[1]})"
    if extra.get("quota"):
        return {**out, "ok": False, "quota": True, "resets_at": extra.get("resets_at"),
                "error": "weekly limit of the free Google plan is used up"}
    if code != 0 or result.get("status") != "SUCCESS":
        tail = " ".join(" ".join(lines[-6:]).split())[:400]
        return {**out, "ok": False, "error": f"antigravity exited with code {code}: {tail}"}
    out["ok"] = code_word in answer
    if not out["ok"]:
        out["error"] = f"Antigravity answered {answer!r} instead of the code in {TEST_FILE}: commands do not work"
    return out


def login(wait_seconds: float = 840, poll: float = 1.0) -> dict:
    """Google sign-in: print the link, wait for the code the admin pastes on the
    Workers page (written to CODE_FILE by the dispatcher), type it into the CLI."""
    env = agy_env()
    ok, status = login_status(env)
    if ok:
        print(f"Already signed in ({status[:120]}). To use another account, press Log out first.", flush=True)
        return {"ok": True, "logged_in": True, "already": True}
    try:
        CODE_FILE.unlink()
    except OSError:
        pass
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
        if not sent and CODE_FILE.exists():
            code = CODE_FILE.read_text(errors="replace").strip()
            CODE_FILE.unlink(missing_ok=True)
            if code:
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
    result = {"ok": ok, "logged_in": ok, "exit_code": proc.returncode}
    if not ok:
        hint = "no code was pasted in time" if not sent else " ".join("".join(output).split())[-300:]
        result["error"] = f"not signed in ({status[:120]}): {hint}"
    return result
