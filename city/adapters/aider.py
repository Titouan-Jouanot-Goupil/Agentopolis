"""The aider adapter: Aider with a model name and an endpoint.

The local-model worker points it at the ollama container
(CITY_MODEL=ollama_chat/<model>, CITY_MODEL_ENDPOINT=http://ollama:11434), on a
network with no internet access.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from city.adapters.common import (LOGS, AdapterError, Unreachable, build_prompt, drop_empty_new_files, handoff_section,
                                  mentioned_files, new_files_named, progress, quota_fields, run_streaming, summary_from,
                                  unreachable_fields)
from city.adapters.handoff import TokenCount

AIDER = shlex.split(os.environ.get("CITY_AIDER_BIN") or shutil.which("aider") or "/opt/aider/bin/aider")


def ollama_models(endpoint: str) -> list[str]:
    try:
        with urllib.request.urlopen(endpoint.rstrip("/") + "/api/tags", timeout=20) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, OSError) as exc:
        raise Unreachable(f"the model server at {endpoint} does not answer: {exc}") from None
    except ValueError as exc:
        raise AdapterError(f"the model server at {endpoint} sent no model list: {exc}") from None
    return [m.get("name", "") for m in data.get("models", [])]


def check_model(model: str, endpoint: str) -> None:
    if not model.startswith(("ollama/", "ollama_chat/")):
        return
    name = model.split("/", 1)[1]
    names = ollama_models(endpoint)
    wanted = {name, name if ":" in name else name + ":latest"}
    if not wanted & set(names):
        raise AdapterError(
            f"model {name} is not pulled on the ollama container "
            f"(run: docker compose exec ollama ollama pull {name}); available: {', '.join(names) or 'none'}"
        )


def base_args(model: str, prompt_file: str, *, commits: bool = True) -> list[str]:
    cmd = [
        *AIDER, "--model", model, "--message-file", prompt_file,
        "--yes-always", "--no-check-update", "--no-show-release-notes", "--analytics-disable",
        "--no-pretty", "--no-fancy-input", "--no-detect-urls", "--no-show-model-warnings",
        "--no-suggest-shell-commands", "--no-gitignore",
        # No dirty commits: the city commits what an earlier run left before this one
        # starts, and a new file the model fills in is committed once, with its content.
        *(["--auto-commits"] if commits else ["--no-auto-commits"]), "--no-dirty-commits",
        "--map-tokens", "0",                       # no repo map: small prompts for a small model
        "--chat-history-file", str(LOGS / "aider.chat.md"),
        "--input-history-file", "/tmp/aider.input.history",
        "--encoding", "utf-8",
    ]
    if os.environ.get("CITY_EDIT_FORMAT"):
        cmd += ["--edit-format", os.environ["CITY_EDIT_FORMAT"]]
    return cmd


def job_text(job: dict) -> str:
    handoff = (job.get("pickup") or {}).get("handoff") or ""
    return "\n".join([job["title"], job["goal"], job.get("context") or "", job.get("done_criteria") or "",
                      handoff_section(handoff, "Next steps", 4000)])


def command(job: dict, model: str, prompt_file: str) -> list[str]:
    """Aider edits only the files in its chat: the tracked files the job names, and
    the new files it names (Aider creates them empty; the run drops those left empty)."""
    cmd = base_args(model, prompt_file)
    text = job_text(job)
    for path in mentioned_files(text) + new_files_named(text):
        cmd += ["--file", path]
    build = job.get("build") or {}
    if build.get("node_modules") and (build.get("build_cmd") or "").strip():
        # The city mounted the project's dependencies: Aider runs the build after its
        # edits and gives the model the errors to fix (a few rounds at most).
        cmd += ["--test-cmd", build["build_cmd"].strip(), "--auto-test"]
    return cmd


def _tokens(number: str, unit: str) -> int:
    return int(float(number.replace(",", "")) * {"k": 1_000, "m": 1_000_000}.get(unit.lower(), 1))


class Tokens(TokenCount):
    """Aider prints "Tokens: 2.1k sent, 85 received." after each message."""
    LINE = re.compile(r"Tokens:\s*(\d[\d.,]*)\s*([kKmM]?)\s*sent,.*?(\d[\d.,]*)\s*([kKmM]?)\s*received", re.I)

    def __init__(self) -> None:
        self.total = 0

    def feed(self, line: str) -> None:
        if m := self.LINE.search(line):
            self.total += _tokens(m[1], m[2]) + _tokens(m[3], m[4])


class Steps:
    """The progress log's steps from Aider's output: the files it edited (its
    commits are logged by the city from git)."""
    EDIT = re.compile(r"^Applied edit to (.+)$")

    def feed(self, line: str) -> str | None:
        m = self.EDIT.match(line.strip())
        return f"edited {m[1]}" if m else None


COST_RE = re.compile(r"Cost: \$(\d+(?:\.\d+)?) message, \$(\d+(?:\.\d+)?) session")
# Aider prints litellm's exception, then its own hint, and exits 0 after giving up.
# litellm names a 429 RateLimitError for most providers, but APIConnectionError for
# an Ollama-style server: any litellm error line that says rate limit or quota counts.
RATE_LIMITED_RE = re.compile(r"litellm\.RateLimitError|API provider has rate limited you"
                             r"|litellm\.\w+Error:.*\b(rate.?limit|quota|429|resource.?exhausted|too many requests)",
                             re.I)
QUOTA_RE = re.compile(r"(rate.?limit|quota|429|resource.?exhausted|too many requests)", re.I)
# Aider gives up on a lost network with exit 0 too: a litellm error line is trusted.
LITELLM_ERROR_RE = re.compile(r"litellm\.\w*Error|APIConnectionError", re.I)


def session_cost(lines: list[str]) -> float | None:
    """Aider's own count of the session's cost in USD (its last "Cost:" line)."""
    cost = None
    for line in lines:
        m = COST_RE.search(line)
        if m:
            cost = float(m.group(2))
    return cost


def aider_env() -> tuple[str, str, dict]:
    model = os.environ.get("CITY_MODEL", "")
    endpoint = os.environ.get("CITY_MODEL_ENDPOINT", "")
    if not model:
        raise AdapterError("no model: set [model] name in the worker file")
    env = dict(os.environ)
    # COLUMNS: Aider wraps its output at 80 columns otherwise, splitting the
    # messages the city reads (a quota error and its reset time) across lines.
    env.update({"LITELLM_LOCAL_MODEL_COST_MAP": "True", "AIDER_ANALYTICS": "false", "COLUMNS": "4000"})
    if endpoint:
        env["OLLAMA_API_BASE"] = endpoint
    return model, endpoint, env


def cost_fields(lines: list[str]) -> dict:
    # Aider counts in USD. The city records it as the same number of EUR, which
    # overcounts a little: the safe side for a monthly cap.
    usd = session_cost(lines)
    return {} if usd is None else {"cost_eur": usd}


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    model, endpoint, env = aider_env()
    if endpoint:
        try:
            check_model(model, endpoint)
        except Unreachable as exc:
            return 1, [str(exc)], {"model": model, "unreachable": True, "unreachable_message": str(exc)[:300]}
    prompt_file = "/tmp/prompt.md"
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(build_prompt(job, commands=False))       # Aider runs no command
    cmd = command(job, model, prompt_file)
    progress("running aider: " + " ".join(a for a in cmd[len(AIDER):] if not a.startswith("/tmp/")))
    new_files = new_files_named(job_text(job))
    try:
        code, lines = run_streaming(cmd, env, timeout, watch=watch)
    finally:
        drop_empty_new_files(new_files)
    extra = {"model": model, **cost_fields(lines)}
    quota = quota_fields(lines, RATE_LIMITED_RE, QUOTA_RE, code)
    if quota:
        extra.update(quota, error="the provider refused the request: quota or rate limit (see the log)")
    elif lost := unreachable_fields(lines, code, LITELLM_ERROR_RE):
        extra.update(lost)
    return code, lines, extra


def handoff(job: dict, prompt: str, name: str, timeout: float) -> tuple[int, list[str], dict]:
    """Ask the model for the handoff file: no commit, no other file."""
    model, _, env = aider_env()
    prompt_file = "/tmp/handoff-prompt.md"
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(prompt)
    cmd = base_args(model, prompt_file, commits=False) + ["--file", name]
    progress(f"running aider for {name}")
    code, lines = run_streaming(cmd, env, timeout)
    return code, lines, quota_fields(lines, RATE_LIMITED_RE, QUOTA_RE, code)


TEST_QUESTION = "What is 17 + 25? Reply with the number only."
TEST_ANSWER = "42"


def ollama_answer(model: str, endpoint: str, timeout: float = 300) -> str:
    """Ask the local model directly: much faster than a whole Aider session on a CPU."""
    body = json.dumps({"model": model.split("/", 1)[1], "prompt": TEST_QUESTION, "stream": False,
                       "options": {"num_predict": 8, "temperature": 0}}).encode()
    req = urllib.request.Request(endpoint.rstrip("/") + "/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return str(json.load(resp).get("response", ""))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AdapterError(f"the model server at {endpoint} did not answer: {exc}") from None


def test() -> dict:
    """Check the CLI, the model and the quota with one tiny question."""
    model, endpoint, env = aider_env()
    try:
        version = subprocess.run([*AIDER, "--version"], capture_output=True, text=True, timeout=120, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AdapterError(f"aider does not start: {exc}") from None
    if version.returncode != 0:
        raise AdapterError(f"aider does not start: {(version.stderr or version.stdout).strip()[-300:]}")
    started = time.monotonic()
    extra: dict = {}
    if endpoint and model.startswith(("ollama/", "ollama_chat/")):
        check_model(model, endpoint)
        answer = ollama_answer(model, endpoint)
    else:
        scratch = tempfile.mkdtemp(prefix="city-test-")
        cmd = [*AIDER, "--model", model, "--message", TEST_QUESTION, "--no-git", "--yes-always",
               "--no-check-update", "--no-show-release-notes", "--analytics-disable", "--no-pretty",
               "--no-fancy-input", "--no-show-model-warnings", "--map-tokens", "0",
               "--chat-history-file", "/tmp/test.chat.md", "--input-history-file", "/tmp/test.input"]
        code, lines = run_streaming(cmd, env, 240, cwd=scratch, echo=lambda *a, **k: None)
        extra.update(cost_fields(lines))
        quota = quota_fields(lines, RATE_LIMITED_RE, QUOTA_RE, code)
        if quota or code != 0:
            return {"ok": False, "quota": False, "model": model, **extra, **quota,
                    "error": ("quota or rate limit: " if quota else f"aider exited with code {code}: ")
                    + " ".join(" ".join(lines[-5:]).split())[:300]}
        answer = summary_from(lines[-12:])       # without banners and the "Tokens: ... Cost:" line
    ok = re.search(rf"(?<!\d){TEST_ANSWER}(?!\d)", answer) is not None
    result = {"ok": ok, "model": model, "answer": " ".join(answer.split())[:200],
              "version": version.stdout.strip()[:80], "answer_seconds": round(time.monotonic() - started), **extra}
    if not ok:
        result["error"] = f"the model answered {result['answer']!r} instead of {TEST_ANSWER}"
    return result
