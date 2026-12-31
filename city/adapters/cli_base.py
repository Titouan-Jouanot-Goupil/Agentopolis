"""What the adapters of signed-in command lines share: the paid variables they refuse, the login
folder, the prompt, asking the CLI a question, the test task and the sign-in. Each adapter keeps
only what its own command line does differently. Standard library only (docs/ADDING-A-WORKER.md)."""

from __future__ import annotations

import json
import os
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from city.adapters.common import AdapterError, run_streaming, strip_ansi

# Environment variables that would make a CLI bill an API instead of using a free login or the
# Pro subscription: the adapter refuses to start when one is set (__main__), and never passes one
# on (clean_env). A name ending in * is a prefix.
AWS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE")
PAID_KEYS = {
    "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_PROFILE",
               "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID", "CLAUDE_CODE_USE_BEDROCK",
               "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "AWS_ACCESS_KEY_ID", "AWS_BEARER_TOKEN_BEDROCK"),
    "codex": ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"),
    "antigravity": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI"),
    # A personal access token or a custom model provider (bring your own key) could bill.
    "copilot": ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "COPILOT_PROVIDER_*"),
    # An xAI/Cursor API key bills; AWS credentials run the CLI's bedrock mode on an AWS account.
    "grok": ("XAI_API_KEY", "GROK_API_KEY", "CURSOR_API_KEY", *AWS, "AWS_BEARER_TOKEN_BEDROCK"),
    # An API key is Kiro's paid headless path; AWS credentials could bill an AWS account.
    "kiro": ("KIRO_API_KEY", *AWS),
}

CODE_FILE = Path(os.environ.get("CITY_SIGNIN_CODE_FILE") or "/tmp/signin-code")   # the code pasted on the website
MAX_ARG_PROMPT = 100_000                # Linux caps one argument at 128 KiB
SIGNIN_SECONDS = 840
TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")


def paid_vars(name: str, env: Iterable[str]) -> list[str]:
    """The variables of env that could bill, for this adapter."""
    keys = PAID_KEYS.get(name, ())
    prefixes = tuple(k[:-1] for k in keys if k.endswith("*"))
    return [k for k in env if k in keys or (prefixes and k.startswith(prefixes))]


def clean_env(name: str, **extra: str) -> dict:
    drop = paid_vars(name, os.environ)
    return {**{k: v for k, v in os.environ.items() if k not in drop}, "NO_COLOR": "1", **extra}


def command(name: str, override: str) -> list[str]:
    """The CLI, or the fake one a test names in the override variable."""
    return shlex.split(os.environ.get(override) or shutil.which(name) or f"/usr/local/bin/{name}")


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


def prompt_text(prompt: str, scratch: str = "/tmp") -> str:
    """The prompt, or, when too long for one argument, a sentence naming the file that holds it."""
    if len(prompt.encode()) <= MAX_ARG_PROMPT:
        return prompt
    path = Path(scratch) / "city-prompt.md"
    path.write_text(prompt, encoding="utf-8")
    return f"Your full task is in the file {path}. Read it completely, then do it."


def prompt_args(prompt: str, scratch: str = "/tmp") -> list[str]:
    """-p with the prompt; --add-dir lets the CLI read a long one's file."""
    text = prompt_text(prompt, scratch)
    return ["-p", text] if text is prompt else ["--add-dir", scratch, "-p", text]


def files_args() -> list[str]:
    """A question's files are outside the working directory: some CLIs must be told they may go there."""
    folder = os.environ.get("CITY_FILES_DIR", "")
    return ["--add-dir", folder] if folder else []


def ask(cmd: list[str], env: dict, timeout: float = 60) -> tuple[int, str]:
    """A short question to the CLI itself (its status, its usage): exit code and text."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL,
                           cwd=tempfile.gettempdir())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AdapterError(f"{Path(cmd[0]).name} does not start: {exc}") from None
    return p.returncode, strip_ansi(p.stdout + "\n" + p.stderr)


def ask_usage(cmd: list[str], env: dict, parse: Callable[[str], tuple | None], timeout: float = 60) -> tuple | None:
    """What the CLI's usage command says, parsed; None when it does not answer."""
    try:
        return parse(ask(cmd, env, timeout)[1])
    except AdapterError:
        return None


def with_usage(fields: dict, used_up: bool, resets_at: str | None, message: str) -> dict:
    """A quota stop's fields, completed by the CLI's usage command: it knows better than the words
    of the output whether the allowance is gone, and when it comes back."""
    if used_up:
        return {"quota": True, "resets_at": resets_at, "quota_message": fields.get("quota_message") or message}
    if fields and resets_at and not fields.get("resets_at"):
        fields["resets_at"] = resets_at
    return fields


def json_result(lines: list[str], wanted: Callable[[dict], bool]) -> dict:
    """The last JSON object a CLI printed (on one line or over several) that is its result."""
    for i in reversed([i for i, ln in enumerate(lines) if ln.lstrip().startswith("{")]):
        try:
            data, _ = json.JSONDecoder().raw_decode("\n".join(lines[i:]).lstrip())      # a warning may follow it
        except ValueError:
            continue
        if isinstance(data, dict) and wanted(data):
            return data
    return {}


def report_fields(default_model: str, answer: str, tokens: int | None = None) -> dict:
    """What every run reports: the model, the answer's end, and the tokens when the CLI counts them."""
    out: dict = {"model": os.environ.get("CITY_MODEL") or default_model}
    if answer.strip():
        out["summary"] = answer.strip()[-8000:]
    if isinstance(tokens, int) and tokens >= 0:
        out["tokens_used"] = tokens
    return out


def end_of(lines: list[str], n: int = 6, chars: int = 400) -> str:
    return " ".join(" ".join(lines[-n:]).split())[:chars]


def shell_test(cli: str, login: str, attempt: Callable[[str, Path], tuple[int, list[str], dict]], *,
               limit: str, how: str = "", details: Callable[[], dict] | None = None,
               explain: Callable[[list[str]], str | None] = lambda lines: None) -> dict:
    """One short task that needs the CLI's shell tool: the answer is a random code only the file
    holds, so a plain question cannot pass it. attempt(question, folder) runs it and gives the exit
    code, the output and the report's fields. limit: what to say when the allowance is used up."""
    scratch = Path(tempfile.mkdtemp(prefix="city-test-"))
    code_word = f"city-{secrets.token_hex(4)}"
    (scratch / TEST_FILE).write_text(code_word + "\n")
    started = time.monotonic()
    code, lines, extra = attempt(TEST_QUESTION, scratch)
    answer = " ".join(str(extra.get("summary") or "").split())[:200]
    out = {"model": extra["model"], "answer": answer, "answer_seconds": round(time.monotonic() - started),
           "login": login, "question": "read a random code from a file with a shell command" + how,
           **(details() if details else {})}
    if extra.get("quota"):
        return {**out, "ok": False, "quota": True, "resets_at": extra.get("resets_at"), "error": limit}
    if code != 0 or extra.get("error"):
        return {**out, "ok": False, "error": extra.get("error") or f"{cli} exited with code {code}: {end_of(lines)}"}
    if code_word in answer:
        return {**out, "ok": True}
    return {**out, "ok": False, "error": explain(lines) or (
        f"{cli.capitalize()} answered {answer!r} instead of the code in {TEST_FILE}: commands do not work")}


def quiet_run(cmd: list[str], env: dict, cwd: Path) -> tuple[int, list[str]]:
    """The test task's run: its output is not a job's log."""
    return run_streaming(cmd, env, 300, cwd=cwd, echo=lambda *a, **k: None)


def already_signed_in(who: str = "") -> dict:
    print(f"Already signed in{who}. To use another account, press Log out first.", flush=True)
    return {"ok": True, "logged_in": True, "already": True}


def signed_in_result(ok: bool, code: int | None, why: str) -> dict:
    result: dict = {"ok": ok, "logged_in": ok, "exit_code": code}
    if not ok:
        result["error"] = f"not signed in{why}".strip()
    return result


def forget_code(path: Path) -> None:
    """A code pasted for an earlier sign-in must not be typed into this one."""
    path.unlink(missing_ok=True)


def pasted_code(path: Path) -> str:
    """The code the admin pasted on the Workers page (the dispatcher writes the file), taken once."""
    if not path.exists():
        return ""
    code = path.read_text(errors="replace").strip()
    path.unlink(missing_ok=True)
    return code
