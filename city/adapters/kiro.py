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
import subprocess
import time

from city.adapters import cli_base as base
from city.adapters.cli_base import home, model_args
from city.adapters.common import (AdapterError, build_prompt, progress, quota_fields, run_streaming, strip_ansi,
                                 unreachable_fields)

DEFAULT_MODEL = "kiro auto"
KIRO = base.command("kiro-cli", "CITY_KIRO_BIN")
SETTINGS = (("app.disableAutoupdates", "true"), ("telemetry.enabled", "false"))

CREDITS_RE = re.compile(r"Credits \(([\d.]+) of ([\d.]+) covered in plan\)")
RESET_RE = re.compile(r"resets on (\d{4}-\d\d-\d\d)")
QUOTA_HIT_RE = re.compile(r"(out of credits|credit (limit|allowance)|monthly (limit|usage) (reached|exceeded)"
                          r"|usage limit (reached|exceeded))", re.I)
QUOTA_RE = re.compile(r"(quota|credits|throttl|rate limit|429|too many requests|limit reached)", re.I)
NOISE_RE = re.compile(r"^\s*(\[tool\]|\[sandbox\]|[▰▱]+ |Logging in)")


def kiro_env() -> dict:
    return base.clean_env("kiro", HOME=str(home()), TERM="dumb")


def apply_settings(env: dict) -> None:
    for key, value in SETTINGS:
        try:
            base.ask([*KIRO, "settings", key, value], env)
        except AdapterError as exc:
            progress(f"kiro-cli kept its own setting for {key}: {exc}")


def whoami(env: dict) -> tuple[bool, str]:
    code, text = base.ask([*KIRO, "whoami"], env)
    return code == 0 and "Logged in" in text, " ".join(text.split())


def require_login(env: dict) -> None:
    ok, status = whoami(env)
    if not ok:
        raise AdapterError("Kiro is not signed in: press Log in on the Workers page"
                           f" ({status[:200] or 'no status'})")


def base_cmd(prompt: str) -> list[str]:
    # The job container is the sandbox: read-only, no capabilities, only the job's folders.
    return [*KIRO, "chat", "--no-interactive", "--trust-all-tools", *model_args(),
            base.prompt_text(prompt)]


def parse_usage(text: str) -> tuple[float, float, str | None] | None:
    m = CREDITS_RE.search(text)
    if not m:
        return None
    reset = RESET_RE.search(text)
    return float(m[1]), float(m[2]), (reset[1] if reset else None)


def usage(env: dict) -> tuple[float, float, str | None] | None:
    return base.ask_usage([*KIRO, "chat", "--no-interactive", "/usage"], env, parse_usage, timeout=120)


def answer_from(lines: list[str]) -> str:
    text = "\n".join(strip_ansi(ln) for ln in lines)
    kept = [ln for ln in text.replace("\r", "\n").splitlines() if ln.strip() and not NOISE_RE.match(ln)]
    return "\n".join(kept).strip()


def quota_check(lines: list[str], code: int, env: dict) -> dict:
    if code == 0:
        return {}
    fields = quota_fields(lines, QUOTA_HIT_RE, QUOTA_RE, code)
    left = usage(env)
    if not left:
        return fields
    return base.with_usage(fields, left[0] >= left[1] > 0, f"{left[2]}T00:00:00+00:00" if left[2] else None,
                           f"monthly credits used up ({left[0]:g} of {left[1]:g})")


def finish(code: int, lines: list[str], env: dict) -> dict:
    extra = base.report_fields(DEFAULT_MODEL, answer_from(lines))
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


def test() -> dict:
    env = kiro_env()
    require_login(env)
    apply_settings(env)

    def attempt(question, scratch):
        code, lines = base.quiet_run(base_cmd(question), env, scratch)
        return code, lines, finish(code, lines, env)

    def details():
        left = usage(env)
        return {"credits": f"{left[0]:g} of {left[1]:g} used" + (f" (resets {left[2]})" if left[2] else "")} if left else {}

    return base.shell_test("kiro", "AWS Builder ID", attempt, details=details,
                           limit="the free plan's monthly credits are used up")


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
        return base.already_signed_in(f" ({status[:120]})")
    apply_settings(env)
    print("Starting the AWS Builder ID sign-in. Open the link below, check the code, sign in with the"
          " Builder ID for the city (free), and approve.", flush=True)
    code, lines = login_stream([*KIRO, "login", "--license", "free", "--use-device-flow"], env, base.SIGNIN_SECONDS)
    ok, status = whoami(env)
    hint = " ".join(answer_from(lines[-6:]).split())[:300]
    return base.signed_in_result(ok, code, f" ({status[:120]}). {hint}")
