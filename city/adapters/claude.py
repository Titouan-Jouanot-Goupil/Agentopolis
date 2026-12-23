"""The claude adapter: Claude Code (unmodified, pinned) on the admin's own Claude subscription.

Used on audit days (worker file `only_during = "audit"`) to spend the Pro allowance that would
otherwise expire, on the admin's own projects. Never an API key and never another provider:
the adapter drops ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_BASE_URL and the
Bedrock/Vertex/Foundry switches from Claude Code's environment, and __main__ refuses to
start when one is set.

Sign-in (`login`): `claude setup-token` (Claude Code's own flow for a long-lived token tied to
the subscription) runs under a pseudo-terminal; it shows a claude.ai link, the admin signs in
and pastes the code on the Workers page (the dispatcher writes it to CODE_FILE in the login
container); the token it prints is saved to <login>/oauth-token (mode 600) and never printed.
Runs pass it as CLAUDE_CODE_OAUTH_TOKEN.

Usage limits: "You've hit your session limit · resets 3:45pm" style messages are quota stops.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import struct
import termios
import re
import secrets
import select
import shlex
import shutil
import tempfile
import time
from pathlib import Path

from city.adapters.common import (WORK, AdapterError, build_prompt, progress, quota_fields, run_streaming, strip_ansi,
                                 unreachable_fields)

DEFAULT_MODEL = "claude default"
CLAUDE = shlex.split(os.environ.get("CITY_CLAUDE_BIN") or shutil.which("claude") or "/usr/local/bin/claude")
PAID_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "AWS_ACCESS_KEY_ID", "AWS_BEARER_TOKEN_BEDROCK")
PAID_SETTINGS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh")
CODE_FILE = Path(os.environ.get("CITY_SIGNIN_CODE_FILE") or "/tmp/signin-code")
MAX_ARG_PROMPT = 100_000
TOKEN_RE = re.compile(r"sk-ant-oat[0-9A-Za-z_-]{20,}")
URL_RE = re.compile(r"https://claude\.ai/oauth/authorize\?[A-Za-z0-9._~/?=&%+-]+")
QUOTA_HIT_RE = re.compile(r"hit your (?:[\w-]+ )?limit|usage limit reached|out of extra usage", re.I)
QUOTA_RE = re.compile(r"(rate limit|429|limit reached|overloaded)", re.I)


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def token_file() -> Path:
    return home() / "oauth-token"


def read_token() -> str:
    try:
        token = token_file().read_text().strip()
    except OSError:
        return ""
    return token if TOKEN_RE.fullmatch(token) else ""


def claude_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in PAID_ENV}
    token = read_token()
    if not token:
        raise AdapterError("Claude is not signed in: press Log in on the Workers page")
    env.update({"CLAUDE_CODE_OAUTH_TOKEN": token, "NO_COLOR": "1", "DISABLE_AUTOUPDATER": "1"})
    return env


def refuse_paid_settings(work: Path = WORK) -> None:
    """A repository's own .claude settings could name an API key or another provider: never run there."""
    for name in ("settings.json", "settings.local.json"):
        path = work / ".claude" / name
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        data = data if isinstance(data, dict) else {}
        env = data.get("env") if isinstance(data.get("env"), dict) else {}
        found = [k for k in PAID_SETTINGS if data.get(k)] + [k for k in env if k.startswith("ANTHROPIC_") or k in PAID_ENV]
        if found:
            raise AdapterError(f".claude/{name} of this project sets {', '.join(sorted(found))}: the city never runs"
                               " Claude with a key or another provider (another worker can take the job)")


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


def prompt_args(prompt: str, scratch: str = "/tmp") -> list[str]:
    if len(prompt.encode()) <= MAX_ARG_PROMPT:
        return ["-p", prompt]
    path = Path(scratch) / "city-prompt.md"
    path.write_text(prompt, encoding="utf-8")
    return ["--add-dir", scratch, "-p", f"Your full task is in the file {path}. Read it completely, then do it."]


def base_cmd(prompt: str) -> list[str]:
    # The job container is the sandbox: read-only, no capabilities, only the job's folders.
    return [*CLAUDE, *prompt_args(prompt), "--dangerously-skip-permissions", "--output-format", "json",
            *model_args()]


def parse_result(lines: list[str]) -> dict:
    for line in reversed(lines):
        text = line.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("type") == "result":
                return data
    return {}


def finish(code: int, lines: list[str]) -> tuple[int, dict]:
    result = parse_result(lines)
    extra: dict = {"model": os.environ.get("CITY_MODEL") or DEFAULT_MODEL}
    answer = str(result.get("result") or "").strip()
    if answer:
        extra["summary"] = answer[-8000:]
    usage = result.get("usage") or {}
    tokens = sum(int(usage.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                                                  "cache_read_input_tokens"))
    if tokens:
        extra["tokens_used"] = tokens
    failed = code != 0 or result.get("is_error") is True
    quota = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code or 1) if failed or not result else {}
    if quota:
        extra.update(quota, error="Claude stopped: usage limit of the subscription (see the log)")
        return code or 1, extra
    if lost := unreachable_fields(lines, code):
        extra.update(lost)
    elif failed and code == 0:
        extra["error"] = "Claude Code ended with an error: " + answer[-300:]
        return 1, extra
    return code, extra


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = claude_env()
    refuse_paid_settings()
    progress("running claude -p (headless, the admin's subscription)")
    code, lines = run_streaming(base_cmd(build_prompt(job)), env, timeout, watch=watch)
    code, extra = finish(code, lines)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    env = claude_env()
    progress(f"running claude -p for {name}")
    code, lines = run_streaming(base_cmd(prompt), env, timeout)
    return code, lines, quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)


TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")


def test() -> dict:
    env = claude_env()
    scratch = tempfile.mkdtemp(prefix="city-test-")
    code_word = f"city-{secrets.token_hex(4)}"
    Path(scratch, TEST_FILE).write_text(code_word + "\n")
    started = time.monotonic()
    code, lines = run_streaming(base_cmd(TEST_QUESTION), env, 300, cwd=scratch, echo=lambda *a, **k: None)
    code, extra = finish(code, lines)
    answer = " ".join(str(extra.get("summary") or "").split())[:200]
    out: dict = {"model": extra["model"], "answer": answer, "answer_seconds": round(time.monotonic() - started),
                 "login": "Claude subscription", "question": "read a random code from a file with a shell command"}
    if extra.get("quota"):
        return {**out, "ok": False, "quota": True, "resets_at": extra.get("resets_at"),
                "error": "the subscription's usage limit is reached"}
    if code != 0:
        return {**out, "ok": False, "error": extra.get("error") or f"claude exited with code {code}"}
    out["ok"] = code_word in answer
    if not out["ok"]:
        out["error"] = f"Claude answered {answer!r} instead of the code in {TEST_FILE}: commands do not work"
    return out


def find_token(screen: str) -> str:
    """The token Claude Code prints, even when its screen wrapped it over lines inside a box:
    the line holding "sk-ant-oat", then the next lines while they hold nothing but token characters."""
    if m := re.search(r"sk-ant-oat[0-9A-Za-z_-]+", screen):
        lines = [re.sub(r"^[\s\u2500-\u257f]+|[\s\u2500-\u257f]+$", "", ln) for ln in screen.replace("\r", "\n").split("\n")]
        for i, line in enumerate(lines):
            if "sk-ant-oat" not in line:
                continue
            token = re.search(r"sk-ant-oat[0-9A-Za-z_-]*", line).group(0)
            if line.endswith(token):                      # the token may go on over the next lines
                for more in lines[i + 1:]:
                    if not re.fullmatch(r"[0-9A-Za-z_-]+", more):
                        break
                    token += more
            if TOKEN_RE.fullmatch(token):
                return token
        return m.group(0) if TOKEN_RE.fullmatch(m.group(0)) else ""
    return ""


def login(wait_seconds: float = 840) -> dict:
    """`claude setup-token` under a pseudo-terminal: print the claude.ai link, type the pasted
    code, save the token it prints to the login volume (never shown)."""
    if read_token():
        print("Already signed in. To use another account, press Log out first.", flush=True)
        return {"ok": True, "logged_in": True, "already": True}
    try:
        CODE_FILE.unlink()
    except OSError:
        pass
    env = {k: v for k, v in os.environ.items() if k not in PAID_ENV}
    env.update({"TERM": "xterm", "HOME": tempfile.mkdtemp(prefix="city-claude-home-")})
    pid, fd = pty.fork()
    if pid == 0:                                             # the child: Claude Code's sign-in screen
        os.execvpe(CLAUDE[0], [*CLAUDE, "setup-token"], env)
    # A very wide terminal: Claude Code wraps the link and the token at the screen's width.
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1000, 0, 0))
    print("Starting the Claude sign-in. Open the claude.ai link below, sign in with your Claude account, then"
          " paste the code it shows into the box on this page.", flush=True)
    buf, shown_url, sent, token = "", False, False, ""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline and not token:
        ready, _, _ = select.select([fd], [], [], 1.0)
        if ready:
            try:
                chunk = os.read(fd, 8192)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk.decode("utf-8", "replace")
            clean = strip_ansi(buf)
            if not shown_url and (m := URL_RE.search(clean)):
                print(m.group(0), flush=True)
                shown_url = True
            token = find_token(clean)
        if shown_url and not sent and CODE_FILE.exists():
            code = CODE_FILE.read_text(errors="replace").strip()
            CODE_FILE.unlink(missing_ok=True)
            if code:
                os.write(fd, code.encode())
                time.sleep(1.5)              # a separate Enter: sent in the same burst, it is taken as part of the paste
                os.write(fd, b"\r")
                sent = True
                print("Code received, checking it...", flush=True)
    try:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
    except OSError:
        pass
    if not token:
        why = "no code was pasted in time" if not sent else "Claude Code printed no token"
        return {"ok": False, "logged_in": False, "error": f"not signed in: {why}"}
    path = token_file()
    path.write_text(token + "\n")
    path.chmod(0o600)
    print("Signed in: the token is saved in the worker's own volume.", flush=True)
    return {"ok": True, "logged_in": True}
