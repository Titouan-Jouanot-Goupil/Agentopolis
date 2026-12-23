"""The copilot adapter: GitHub Copilot CLI signed in with a GitHub account on the Copilot Free plan.

Never a token in the environment and never a custom model provider: the adapter
drops COPILOT_GITHUB_TOKEN, GH_TOKEN, GITHUB_TOKEN and every COPILOT_PROVIDER_*
variable from the CLI's environment (__main__ refuses to start when one is set),
because a personal access token or a bring-your-own-key provider could bill.

The login lives in the worker's own Docker volume, mounted at $CITY_LOGIN_DIR and
used as COPILOT_HOME. The city writes settings.json there on every start with
storeTokenPlaintext = true, so the CLI keeps its OAuth token in config.json
(a JSON file with // comments) instead of a system keyring the container lacks.

Sign-in (`login`): `copilot login --device-code` prints https://github.com/login/device
and a one-time code; the Workers page shows both, like Codex's.

Copilot prints "Start 'copilot' and run the '/login' command" and exits 0 when it is
not signed in, so the adapter checks config.json itself before every run.

Usage: each run writes --usage-output-file; its token counts go to the report. The
Free plan's AI-credit allowance is not published: a quota stop is recognised from
the CLI's words, and the worker file's [limits] reset decides when it wakes up.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import tempfile
import time
from pathlib import Path

from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming,
                                 unreachable_fields)

DEFAULT_MODEL = "copilot auto"
COPILOT = shlex.split(os.environ.get("CITY_COPILOT_BIN") or shutil.which("copilot") or "/usr/local/bin/copilot")
TOKEN_ENV = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
SETTINGS = {"storeTokenPlaintext": True, "autoUpdate": False}
MAX_ARG_PROMPT = 100_000

NOT_SIGNED_IN_RE = re.compile(r"run the '/login' command|not (signed|logged) in|authentication required", re.I)
QUOTA_HIT_RE = re.compile(r"(AI credit (allowance|limit|budget)|out of (AI )?credits|usage limit (reached|exceeded)"
                          r"|monthly limit|weekly limit|quota exceeded)", re.I)
QUOTA_RE = re.compile(r"(quota|rate limit|429|too many requests|limit reached|exceeded|credits)", re.I)


def paid_env(env: dict) -> list[str]:
    return [k for k in env if k in TOKEN_ENV or k.startswith("COPILOT_PROVIDER_")]


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def copilot_env() -> dict:
    h = home()
    (h / "settings.json").write_text(json.dumps(SETTINGS, indent=2) + "\n")
    env = {k: v for k, v in os.environ.items() if k not in paid_env(os.environ)}
    env.update({"COPILOT_HOME": str(h), "NO_COLOR": "1", "COPILOT_AUTO_UPDATE": "false"})
    return env


def read_config(h: Path) -> dict:
    try:
        text = (h / "config.json").read_text(errors="replace")
    except OSError:
        return {}
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    try:
        data = json.loads(body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def signed_in_as(h: Path) -> str | None:
    cfg = read_config(h)
    tokens = cfg.get("authTokens")
    users = cfg.get("loggedInUsers")
    if not (isinstance(tokens, dict) and tokens and isinstance(users, list) and users):
        return None
    user = users[0] if isinstance(users[0], dict) else {}
    return str(user.get("login") or "a GitHub account")


def require_login() -> str:
    who = signed_in_as(home())
    if not who:
        raise AdapterError("Copilot is not signed in: press Log in on the Workers page")
    return who


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


def prompt_args(prompt: str, scratch: str = "/tmp") -> list[str]:
    if len(prompt.encode()) <= MAX_ARG_PROMPT:
        return ["-p", prompt]
    path = Path(scratch) / "city-prompt.md"
    path.write_text(prompt, encoding="utf-8")
    return ["--add-dir", scratch, "-p", f"Your full task is in the file {path}. Read it completely, then do it."]


def base_cmd(prompt: str, usage_file: Path) -> list[str]:
    # The job container is the sandbox: read-only, no capabilities, only the job's folders.
    return [*COPILOT, *prompt_args(prompt), "--allow-all-tools", "--no-color", "--usage-output-file", str(usage_file),
            *model_args()]


def usage_tokens(usage_file: Path) -> int | None:
    try:
        data = json.loads(usage_file.read_text())
    except (OSError, ValueError):
        return None
    total = 0
    for m in (data.get("modelMetrics") or {}).values():
        u = (m or {}).get("usage") or {}
        total += int(u.get("inputTokens") or 0) + int(u.get("outputTokens") or 0)
    return total


def answer_from(lines: list[str]) -> str:
    """The reply: the output before the CLI's closing summary (Changes / AI Credits / Tokens)."""
    out: list[str] = []
    for line in lines:
        if re.match(r"^\s*(Changes|AI Credits|Requests|Tokens|Resume)\s{2,}", line):
            break
        out.append(line)
    return "\n".join(out).strip()


def check(lines: list[str], code: int, usage_file: Path) -> tuple[int, dict]:
    extra: dict = {"model": os.environ.get("CITY_MODEL") or DEFAULT_MODEL}
    tokens = usage_tokens(usage_file)
    if tokens is not None:
        extra["tokens_used"] = tokens
    answer = answer_from(lines)
    if answer:
        extra["summary"] = answer[-8000:]
    # It exits 0 when signed out; its answer may speak of sign-ins too (a job about them).
    if (code and any(NOT_SIGNED_IN_RE.search(ln) for ln in lines[-20:])) or (
            len(lines) < 10 and any("run the '/login' command" in ln for ln in lines)):
        extra["error"] = "Copilot is not signed in: press Log in on the Workers page"
        return (code or 1), extra
    quota = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)
    if quota:
        extra.update(quota, error="Copilot stopped: AI-credit allowance of the Copilot Free plan (see the log)")
    elif lost := unreachable_fields(lines, code):
        extra.update(lost)
    return code, extra


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = copilot_env()
    who = require_login()
    usage_file = Path(tempfile.mkdtemp(prefix="city-usage-")) / "usage.json"
    progress(f"running copilot -p (signed in as {who})")
    code, lines = run_streaming(base_cmd(build_prompt(job), usage_file), env, timeout, watch=watch)
    code, extra = check(lines, code, usage_file)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    env = copilot_env()
    usage_file = Path(tempfile.mkdtemp(prefix="city-usage-")) / "usage.json"
    progress(f"running copilot -p for {name}")
    code, lines = run_streaming(base_cmd(prompt, usage_file), env, timeout)
    return code, lines, quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)


TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")


def test() -> dict:
    """One short task that needs the CLI's shell tool: the answer is a random code only the file holds."""
    env = copilot_env()
    who = require_login()
    scratch = tempfile.mkdtemp(prefix="city-test-")
    code_word = f"city-{secrets.token_hex(4)}"
    Path(scratch, TEST_FILE).write_text(code_word + "\n")
    usage_file = Path(scratch) / "usage.json"
    started = time.monotonic()
    code, lines = run_streaming(base_cmd(TEST_QUESTION, usage_file), env, 300, cwd=scratch, echo=lambda *a, **k: None)
    code, extra = check(lines, code, usage_file)
    answer = " ".join(answer_from(lines).split())[:200]
    out: dict = {"model": extra["model"], "answer": answer, "answer_seconds": round(time.monotonic() - started),
                 "login": f"GitHub ({who})", "question": "read a random code from a file with a shell command"}
    if extra.get("quota"):
        return {**out, "ok": False, "quota": True, "resets_at": extra.get("resets_at"),
                "error": "the Copilot Free plan's AI-credit allowance is used up"}
    if extra.get("error") or code != 0:
        tail = " ".join(" ".join(lines[-6:]).split())[:400]
        return {**out, "ok": False, "error": extra.get("error") or f"copilot exited with code {code}: {tail}"}
    out["ok"] = code_word in answer
    if not out["ok"]:
        out["error"] = f"Copilot answered {answer!r} instead of the code in {TEST_FILE}: commands do not work"
    return out


def login() -> dict:
    """GitHub device-code sign-in: prints https://github.com/login/device and a one-time code."""
    env = copilot_env()
    who = signed_in_as(home())
    if who:
        print(f"Already signed in as {who}. To use another account, press Log out first.", flush=True)
        return {"ok": True, "logged_in": True, "already": True}
    print("Starting the GitHub device sign-in. Open the link below, sign in with the GitHub account for the"
          " city, and enter the code.", flush=True)
    code, lines = run_streaming([*COPILOT, "login", "--device-code"], env, 840, cwd=str(home()))
    who = signed_in_as(home())
    result = {"ok": bool(who), "logged_in": bool(who), "exit_code": code}
    if not who:
        hint = " ".join(" ".join(lines[-4:]).split())[:300]
        result["error"] = f"not signed in. {hint}".strip()
    return result
