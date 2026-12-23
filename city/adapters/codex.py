"""The codex adapter: Codex CLI signed in with a free ChatGPT account.

Never an API key: the adapter refuses to start if OPENAI_API_KEY, CODEX_API_KEY
or CODEX_ACCESS_TOKEN is set (see cli_base.PAID_KEYS), forces ChatGPT login in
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
from pathlib import Path

from city.adapters import cli_base as base
from city.adapters.cli_base import home, model_args
from city.adapters.common import (AdapterError, LOGS, build_prompt, progress, quota_fields, run_streaming,
                                 unreachable_fields)
from city.adapters.handoff import TokenCount

DEFAULT_MODEL = "codex default"
CODEX = base.command("codex", "CITY_CODEX_BIN")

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


def codex_env() -> dict:
    h = home()
    (h / "config.toml").write_text(CONFIG)
    return base.clean_env("codex", CODEX_HOME=str(h), RUST_LOG="error")


def login_status(env: dict) -> str:
    return " ".join(base.ask([*CODEX, "login", "status"], env)[1].split())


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


def sandbox() -> str:
    return options().get("sandbox", "container")


def base_cmd(answer_file: Path, *more: str) -> list[str]:
    # By default the container is the sandbox: read-only, no capabilities, only the job's folders.
    allowed = ["--sandbox", "workspace-write"] if sandbox() == "codex" else ["--dangerously-bypass-approvals-and-sandbox"]
    return [*CODEX, "exec", "--color", "never", "--ephemeral", *more, *allowed, *model_args(),
            "--output-last-message", str(answer_file)]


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


def finish(code: int, lines: list[str], answer_file: Path) -> dict:
    try:
        answer = answer_file.read_text(errors="replace")
    except OSError:
        answer = ""
    extra = base.report_fields(DEFAULT_MODEL, answer)
    quota = quota_fields(lines, USAGE_LIMIT_RE, QUOTA_RE, code)
    if quota:
        extra.update(quota, error="Codex stopped: usage limit of the ChatGPT plan (see the log)")
    elif lost := unreachable_fields(lines, code):
        extra.update(lost)
    return extra


def ask_codex(prompt: str, prompt_file: str, answer_file: Path, env: dict, timeout: float,
              watch=None) -> tuple[int, list[str]]:
    Path(prompt_file).write_text(prompt, encoding="utf-8")
    return run_streaming([*base_cmd(answer_file), "-"], env, timeout, stdin_path=prompt_file, watch=watch)


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = codex_env()
    require_chatgpt_login(env)
    last = LOGS / "codex.last-message.md"
    progress(f"running codex exec (sandbox: {sandbox()})")
    code, lines = ask_codex(build_prompt(job), "/tmp/prompt.md", last, env, timeout, watch)
    return code, lines, finish(code, lines, last)


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    """Ask Codex for the handoff file, in a new session that reads the branch and the
    progress log in the prompt."""
    env = codex_env()
    progress(f"running codex exec for {name}")
    code, lines = ask_codex(prompt, "/tmp/handoff-prompt.md", LOGS / "codex.handoff-message.md", env, timeout)
    return code, lines, quota_fields(lines, USAGE_LIMIT_RE, QUOTA_RE, code)


HOST_MISSING_RE = re.compile(r"code-mode host .*not found", re.I)


def host_missing(lines: list[str]) -> str | None:
    if any(HOST_MISSING_RE.search(ln) for ln in lines):
        return ("Codex could not run a command: codex-code-mode-host is missing from the image."
                " Rebuild it: docker compose --profile workers build")
    return None


def test() -> dict:
    """Run with the worker's own sandbox setting, like a job."""
    env = codex_env()
    require_chatgpt_login(env)

    def attempt(question, scratch):
        last = scratch / "answer.txt"
        code, lines = base.quiet_run([*base_cmd(last, "--skip-git-repo-check"), question], env, scratch)
        return code, lines, finish(code, lines, last)

    return base.shell_test("codex", "ChatGPT", attempt, how=f" ({sandbox()} sandbox)", explain=host_missing,
                           limit="usage limit of the ChatGPT plan")


def login() -> dict:
    """Device-code sign-in: prints a link and a one-time code to open on any device.
    Device code login must be allowed in the ChatGPT account's security settings."""
    env = codex_env()
    if "Logged in using ChatGPT" in login_status(env):
        return base.already_signed_in(" with ChatGPT")
    print("Starting the ChatGPT device sign-in. Open the link below on any device, sign in with the"
          " free ChatGPT account made for the city, and enter the code.", flush=True)
    code, lines = run_streaming([*CODEX, "login", "--device-auth"], env, base.SIGNIN_SECONDS, cwd=str(home()))
    status = login_status(env)
    return base.signed_in_result("Logged in using ChatGPT" in status, code,
                                 f" ({status[:120]}). {base.end_of(lines, 4, 300)}")
