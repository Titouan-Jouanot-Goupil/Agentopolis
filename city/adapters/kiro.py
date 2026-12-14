"""The kiro adapter: Kiro CLI (Amazon) signed in with a free AWS Builder ID (the KIRO FREE plan).

Never an API key: the adapter drops KIRO_API_KEY and AWS credential variables from
the CLI's environment (__main__ refuses to start when one is set): an API key is the
paid headless path, and AWS credentials could bill an AWS account.

The login lives in the worker's own Docker volume, mounted at $CITY_LOGIN_DIR and used
as the CLI's HOME: Kiro keeps it in ~/.local/share/kiro-cli/data.sqlite3, no keyring.
Before every run the adapter turns off automatic updates and telemetry in the CLI's
settings (~/.kiro/settings/cli.json).

Sign-in (`login`): `kiro-cli login --license free --use-device-flow` prints a
view.awsapps.com device link and a code; the Workers page shows both.

Quota: the free plan has a monthly credit allowance. `kiro-cli chat --no-interactive
/usage` prints "Credits (0.04 of 50 covered in plan)" and "resets on 2027-01-01":
after a failed run the adapter asks it, and a used-up allowance is a quota stop until
that date.
"""

from __future__ import annotations

import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming, strip_ansi,
                                 unreachable_fields)

DEFAULT_MODEL = "kiro auto"
KIRO = shlex.split(os.environ.get("CITY_KIRO_BIN") or shutil.which("kiro-cli") or "/usr/local/bin/kiro-cli")
PAID_ENV = ("KIRO_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE")
MAX_ARG_PROMPT = 100_000
SETTINGS = (("app.disableAutoupdates", "true"), ("telemetry.enabled", "false"))

CREDITS_RE = re.compile(r"Credits \(([\d.]+) of ([\d.]+) covered in plan\)")
RESET_RE = re.compile(r"resets on (\d{4}-\d\d-\d\d)")
QUOTA_HIT_RE = re.compile(r"(out of credits|credit (limit|allowance)|monthly (limit|usage) (reached|exceeded)"
                          r"|usage limit (reached|exceeded))", re.I)
QUOTA_RE = re.compile(r"(quota|credits|throttl|rate limit|429|too many requests|limit reached)", re.I)
NOISE_RE = re.compile(r"^\s*(\[tool\]|\[sandbox\]|[▰▱]+ |Logging in)")


def home() -> Path:
    d = Path(os.environ.get("CITY_LOGIN_DIR") or "/login")
    if not d.is_dir():
        raise AdapterError(f"the worker's login folder {d} is missing")
    return d


def kiro_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in PAID_ENV}
    env.update({"HOME": str(home()), "NO_COLOR": "1", "TERM": "dumb"})
    return env


def apply_settings(env: dict) -> None:
    for key, value in SETTINGS:
        try:
            subprocess.run([*KIRO, "settings", key, value], capture_output=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass


def whoami(env: dict) -> tuple[bool, str]:
    try:
        p = subprocess.run([*KIRO, "whoami"], capture_output=True, text=True, timeout=60, env=env,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AdapterError(f"kiro-cli does not start: {exc}") from None
    text = " ".join(strip_ansi(p.stdout + " " + p.stderr).split())
    return p.returncode == 0 and "Logged in" in text, text


def require_login(env: dict) -> None:
    ok, status = whoami(env)
    if not ok:
        raise AdapterError("Kiro is not signed in: press Log in on the Workers page"
                           f" ({status[:200] or 'no status'})")


def model_args() -> list[str]:
    model = os.environ.get("CITY_MODEL", "")
    return ["--model", model] if model else []


def prompt_arg(prompt: str, scratch: str = "/tmp") -> str:
    if len(prompt.encode()) <= MAX_ARG_PROMPT:
        return prompt
    path = Path(scratch) / "city-prompt.md"
    path.write_text(prompt, encoding="utf-8")
    return f"Your full task is in the file {path}. Read it completely, then do it."


def base_cmd(prompt: str) -> list[str]:
    # The job container is the sandbox: read-only, no capabilities, only the job's folders.
    return [*KIRO, "chat", "--no-interactive", "--trust-all-tools", *model_args(), prompt_arg(prompt)]


def parse_usage(text: str) -> tuple[float, float, str | None] | None:
    m = CREDITS_RE.search(text)
    if not m:
        return None
    reset = RESET_RE.search(text)
    return float(m[1]), float(m[2]), (reset[1] if reset else None)


def usage(env: dict) -> tuple[float, float, str | None] | None:
    try:
        p = subprocess.run([*KIRO, "chat", "--no-interactive", "/usage"], capture_output=True, text=True,
                           timeout=120, env=env, stdin=subprocess.DEVNULL, cwd=tempfile.gettempdir())
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_usage(strip_ansi(p.stdout + "\n" + p.stderr))


def answer_from(lines: list[str]) -> str:
    text = "\n".join(strip_ansi(ln) for ln in lines)
    kept = [ln for ln in text.replace("\r", "\n").splitlines() if ln.strip() and not NOISE_RE.match(ln)]
    return "\n".join(kept).strip()


def quota_check(lines: list[str], code: int, env: dict) -> dict:
    if code == 0:
        return {}
    fields = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)
    left = usage(env)
    if left and left[0] >= left[1] > 0:
        resets = f"{left[2]}T00:00:00+00:00" if left[2] else None
        fields = {"quota": True, "resets_at": resets,
                  "quota_message": fields.get("quota_message") or f"monthly credits used up ({left[0]:g} of {left[1]:g})"}
    elif fields and left and left[2] and not fields.get("resets_at"):
        fields["resets_at"] = f"{left[2]}T00:00:00+00:00"
    return fields


def finish(code: int, lines: list[str], env: dict) -> dict:
    extra: dict = {"model": os.environ.get("CITY_MODEL") or DEFAULT_MODEL}
    answer = answer_from(lines)
    if answer:
        extra["summary"] = answer[-8000:]
    quota = quota_check(lines, code, env)
    if quota:
        extra.update(quota, error="Kiro stopped: monthly credits of the free plan (see the log)")
    elif lost := unreachable_fields(lines, code):
        extra.update(lost)
    return extra


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    env = kiro_env()
    require_login(env)
    apply_settings(env)
    progress("running kiro-cli chat --no-interactive")
    code, lines = run_streaming(base_cmd(build_prompt(job)), env, timeout, watch=watch)
    return code, lines, finish(code, lines, env)


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    env = kiro_env()
    progress(f"running kiro-cli for {name}")
    code, lines = run_streaming(base_cmd(prompt), env, timeout)
    return code, lines, quota_check(lines, code, env)


TEST_FILE = "city-check.txt"
TEST_QUESTION = (f"Run the shell command `cat {TEST_FILE}` in the current folder, then reply with the exact"
                 " text it printed and nothing else.")


def test() -> dict:
    """One short task that needs the shell tool: the answer is a random code only the file holds."""
    env = kiro_env()
    require_login(env)
    apply_settings(env)
    scratch = tempfile.mkdtemp(prefix="city-test-")
    code_word = f"city-{secrets.token_hex(4)}"
    Path(scratch, TEST_FILE).write_text(code_word + "\n")
    started = time.monotonic()
    code, lines = run_streaming(base_cmd(TEST_QUESTION), env, 300, cwd=scratch, echo=lambda *a, **k: None)
    extra = finish(code, lines, env)
    answer = " ".join(answer_from(lines).split())[:200]
    out: dict = {"model": extra["model"], "answer": answer, "answer_seconds": round(time.monotonic() - started),
                 "login": "AWS Builder ID", "question": "read a random code from a file with a shell command"}
    left = usage(env)
    if left:
        out["credits"] = f"{left[0]:g} of {left[1]:g} used" + (f" (resets {left[2]})" if left[2] else "")
    if extra.get("quota"):
        return {**out, "ok": False, "quota": True, "resets_at": extra.get("resets_at"),
                "error": "the free plan's monthly credits are used up"}
    if code != 0:
        tail = " ".join(" ".join(lines[-6:]).split())[:400]
        return {**out, "ok": False, "error": f"kiro-cli exited with code {code}: {tail}"}
    out["ok"] = code_word in answer
    if not out["ok"]:
        out["error"] = f"Kiro answered {answer!r} instead of the code in {TEST_FILE}: commands do not work"
    return out


def login_stream(cmd: list[str], env: dict, timeout: float) -> tuple[int, list[str]]:
    """Run the sign-in, printing its lines but not its spinner ("\u25b0\u25b1... Logging in..."
    redrawn with carriage returns), which would flood the Workers page's output."""
    proc = subprocess.Popen(cmd, env=env, cwd=str(home()), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL)
    assert proc.stdout is not None
    lines: list[str] = []
    buf = ""
    deadline = time.monotonic() + timeout

    def emit(text: str) -> None:
        text = strip_ansi(text).strip()
        if text and not NOISE_RE.match(text):
            lines.append(text)
            print(text, flush=True)

    fd = proc.stdout.fileno()
    while True:
        if time.monotonic() > deadline:
            proc.kill()
            break
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
        *parts, buf = re.split(r"[\r\n]", buf)
        for part in parts:
            emit(part)
    emit(buf)
    return proc.wait(), lines


def login() -> dict:
    """Builder ID device sign-in: prints a view.awsapps.com link and a code."""
    env = kiro_env()
    ok, status = whoami(env)
    if ok:
        print(f"Already signed in ({status[:120]}). To use another account, press Log out first.", flush=True)
        return {"ok": True, "logged_in": True, "already": True}
    apply_settings(env)
    print("Starting the AWS Builder ID sign-in. Open the link below, check the code, sign in with the"
          " Builder ID for the city (free), and approve.", flush=True)
    code, lines = login_stream([*KIRO, "login", "--license", "free", "--use-device-flow"], env, 840)
    ok, status = whoami(env)
    result = {"ok": ok, "logged_in": ok, "exit_code": code}
    if not ok:
        hint = " ".join(answer_from(lines[-6:]).split())[:300]
        result["error"] = f"not signed in ({status[:120]}). {hint}".strip()
    return result
