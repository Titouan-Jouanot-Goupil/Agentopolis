"""The codex adapter: Codex CLI signed in with a free ChatGPT account.

Never an API key: the adapter refuses to start if OPENAI_API_KEY, CODEX_API_KEY
or CODEX_ACCESS_TOKEN is set (see __main__.PAID_KEYS), forces ChatGPT login in
Codex's own config, and checks `codex login status` before every run.

The login lives in the worker's own Docker volume, mounted at $CITY_LOGIN_DIR
and used as CODEX_HOME. The city owns config.toml there and rewrites it on
every start.

Sandbox ([codex] sandbox in the worker file):
- "container" (default): the job container is the sandbox: read-only, no
  capabilities, only the job's folders. Codex runs without its own sandbox,
  which needs user namespaces that hardened containers do not have. A job can
  then read this worker's ChatGPT login: use an account made for the city.
- "codex": Codex's own sandbox (workspace-write), for hosts that allow it.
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
from pathlib import Path

from city.adapters.common import (AdapterError, LOGS, build_prompt, progress, quota_fields, run_streaming,
                                 unreachable_fields)
from city.adapters.handoff import TokenCount

DEFAULT_MODEL = "codex default"
CODEX = shlex.split(os.environ.get("CITY_CODEX_BIN") or shutil.which("codex") or "/usr/local/bin/codex")

# The city's config for Codex: ChatGPT login only, credentials in a file in the
# volume, no update checks, no analytics, no saved transcripts.
CONFIG = """# Written by the city on every start: edits here are lost.
forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
check_for_update_on_startup = false

[analytics]
enabled = false

[history]
persistence = "none"
"""

# Codex 0.172.0 says "You’ve hit your usage limit." (curly apostrophe), then
# " Try again at 3:12 PM." or " Try again at Dec 7th, 2026 3:12 PM." (container time, UTC)
# when it knows the reset, or " Try again later." when it does not.
USAGE_LIMIT_RE = re.compile(r"you['’]?ve hit your usage limit", re.I)
QUOTA_RE = re.compile(r"(usage limit|rate limit|quota|429|too many requests|try again (in|at))", re.I)


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def codex_env() -> dict:
    h = home()
    (h / "config.toml").write_text(CONFIG)
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN")}
    env.update({"CODEX_HOME": str(h), "NO_COLOR": "1", "RUST_LOG": "error"})
    return env


def login_status(env: dict) -> str:
    try:
        p = subprocess.run([*CODEX, "login", "status"], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AdapterError(f"codex does not start: {exc}") from None
    return " ".join((p.stdout + " " + p.stderr).split())


def require_chatgpt_login(env: dict) -> None:
    status = login_status(env)
    if "Logged in using ChatGPT" in status:
        return
    if "API key" in status:
        raise AdapterError("Codex is set up with an API key, which would be billed: press Log out, then"
                           " Log in with the free ChatGPT account")
    raise AdapterError("Codex is not signed in with ChatGPT: press Log in on the Workers page"
                       f" ({status[:200] or 'no status'})")


def options() -> dict:
    try:
        data = json.loads(os.environ.get("CITY_OPTIONS") or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def exec_args(sandbox: str) -> list[str]:
    if sandbox == "codex":
        return ["--sandbox", "workspace-write"]
    return ["--dangerously-bypass-approvals-and-sandbox"]     # the container is the sandbox


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


class Tokens(TokenCount):
    """Codex prints "tokens used" and the session's total on the next line, at the end."""
    INLINE = re.compile(r"^tokens used:?\s*([\d,]+)$", re.I)

    def __init__(self) -> None:
        self.total = 0
        self._next = False

    def feed(self, line: str) -> None:
        text = line.strip()
        if self._next:
            self._next = False
            if re.fullmatch(r"[\d,]+", text):
                self.total = int(text.replace(",", ""))
            return
        if text.lower() == "tokens used":
            self._next = True
        elif m := self.INLINE.match(text):
            self.total = int(m[1].replace(",", ""))


class Steps:
    """The progress log's steps from Codex's output: each command and its result.
        exec
        /usr/bin/bash -lc 'git status' in /work
         succeeded in 12ms:        (or: exited 1 in 40ms:)"""
    CMD = re.compile(r"^(.+?) in (/\S*)$")
    RESULT = re.compile(r"^\s*(succeeded|exited (-?\d+)|failed|declined)\b")

    def __init__(self) -> None:
        self.state: str | None = None
        self.cmd = ""

    @staticmethod
    def readable(cmd: str) -> str:
        for prefix in ("/usr/bin/bash -lc ", "/bin/bash -lc ", "bash -lc ", "/bin/sh -c "):
            if cmd.startswith(prefix):
                cmd = cmd[len(prefix):]
                if len(cmd) >= 2 and cmd[0] == cmd[-1] and cmd[0] in "'\"":
                    cmd = cmd[1:-1]
                break
        return cmd[:200]

    def feed(self, line: str) -> str | None:
        text = line.rstrip()
        if self.state == "exec":
            m = self.CMD.match(text)
            self.state, self.cmd = ("cmd", m[1]) if m else (None, "")
            return None
        if self.state == "cmd":
            self.state = None
            m = self.RESULT.match(text)
            if not m:
                return None
            result = "ok" if m[1] == "succeeded" else (f"exit {m[2]}" if m[2] else m[1])
            return f"ran: {self.readable(self.cmd)} → {result}"
        if text == "exec":
            self.state = "exec"
        return None


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = codex_env()
    require_chatgpt_login(env)
    prompt_file = "/tmp/prompt.md"
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(build_prompt(job))
    last = LOGS / "codex.last-message.md"
    sandbox = options().get("sandbox", "container")
    cmd = [*CODEX, "exec", "--color", "never", "--ephemeral", *exec_args(sandbox), *model_args(),
           "--output-last-message", str(last), "-"]
    progress(f"running codex exec (sandbox: {sandbox})")
    code, lines = run_streaming(cmd, env, timeout, stdin_path=prompt_file, watch=watch)
    extra: dict = {"model": os.environ.get("CITY_MODEL") or DEFAULT_MODEL}
    try:
        answer = last.read_text(errors="replace").strip()
    except OSError:
        answer = ""
    if answer:
        extra["summary"] = answer[-8000:]
    quota = quota_fields(lines, USAGE_LIMIT_RE, QUOTA_RE, code)
    if quota:
        extra.update(quota, error="Codex stopped: usage limit of the ChatGPT plan (see the log)")
    elif lost := unreachable_fields(lines, code):
        extra.update(lost)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    """Ask Codex for the handoff file, in a new session that reads the branch and the
    progress log in the prompt."""
    env = codex_env()
    prompt_file = "/tmp/handoff-prompt.md"
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(prompt)
    sandbox = options().get("sandbox", "container")
    cmd = [*CODEX, "exec", "--color", "never", "--ephemeral", *exec_args(sandbox), *model_args(),
           "--output-last-message", str(LOGS / "codex.handoff-message.md"), "-"]
    progress(f"running codex exec for {name}")
    code, lines = run_streaming(cmd, env, timeout, stdin_path=prompt_file)
    return code, lines, quota_fields(lines, USAGE_LIMIT_RE, QUOTA_RE, code)


TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")
HOST_MISSING_RE = re.compile(r"code-mode host .*not found", re.I)


def test() -> dict:
    """One short task that needs Codex's command tool, run with the worker's own
    sandbox setting, like a job: the answer is a random code only the file holds.
    A plain question would pass even when every command fails."""
    env = codex_env()
    require_chatgpt_login(env)
    scratch = tempfile.mkdtemp(prefix="city-test-")
    code_word = f"city-{secrets.token_hex(4)}"
    Path(scratch, TEST_FILE).write_text(code_word + "\n")
    last = Path(scratch) / "answer.txt"
    sandbox = options().get("sandbox", "container")
    cmd = [*CODEX, "exec", "--color", "never", "--ephemeral", "--skip-git-repo-check", *exec_args(sandbox),
           *model_args(), "--output-last-message", str(last), TEST_QUESTION]
    started = time.monotonic()
    code, lines = run_streaming(cmd, env, 300, cwd=scratch, echo=lambda *a, **k: None)
    answer = last.read_text(errors="replace").strip() if last.exists() else ""
    result: dict = {"model": os.environ.get("CITY_MODEL") or "codex default", "answer": " ".join(answer.split())[:200],
                    "answer_seconds": round(time.monotonic() - started), "login": "ChatGPT",
                    "question": f"read a random code from a file with a shell command ({sandbox} sandbox)"}
    quota = quota_fields(lines, USAGE_LIMIT_RE, QUOTA_RE, code)
    if quota or code != 0:
        tail = " ".join(" ".join(lines[-6:]).split())[:400]
        return {**result, "ok": False, "quota": False, **quota,
                "error": ("usage limit of the ChatGPT plan: " if quota else f"codex exited with code {code}: ") + tail}
    ok = code_word in answer
    result["ok"] = ok
    if not ok:
        if any(HOST_MISSING_RE.search(ln) for ln in lines):
            result["error"] = ("Codex could not run a command: codex-code-mode-host is missing from the image."
                               " Rebuild it: docker compose --profile workers build")
        else:
            result["error"] = f"Codex answered {result['answer']!r} instead of the code in {TEST_FILE}: commands do not work"
    return result


def login() -> dict:
    """Device-code sign-in: prints a link and a one-time code to open on any device.
    Device code login must be allowed in the ChatGPT account's security settings."""
    env = codex_env()
    if "Logged in using ChatGPT" in login_status(env):
        print("Already signed in with ChatGPT. To use another account, press Log out first.", flush=True)
        return {"ok": True, "logged_in": True, "already": True}
    print("Starting the ChatGPT device sign-in. Open the link below on any device, sign in with the"
          " free ChatGPT account made for the city, and enter the code.", flush=True)
    code, lines = run_streaming([*CODEX, "login", "--device-auth"], env, 840, cwd=str(home()))
    status = login_status(env)
    ok = "Logged in using ChatGPT" in status
    result = {"ok": ok, "logged_in": ok, "exit_code": code}
    if not ok:
        hint = " ".join(" ".join(lines[-4:]).split())[:300]
        result["error"] = f"not signed in ({status[:120]}). {hint}".strip()
    return result
