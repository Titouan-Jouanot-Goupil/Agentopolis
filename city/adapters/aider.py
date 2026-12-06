"""The aider adapter: Aider with a model name and an endpoint.

The local-model worker points it at the ollama container
(CITY_MODEL=ollama_chat/<model>, CITY_MODEL_ENDPOINT=http://ollama:11434), on a
network with no internet access.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import urllib.error
import urllib.request

from city.adapters.common import AdapterError, LOGS, build_prompt, mentioned_files, progress, run_streaming

AIDER = shlex.split(os.environ.get("CITY_AIDER_BIN") or shutil.which("aider") or "/opt/aider/bin/aider")


def ollama_models(endpoint: str) -> list[str]:
    try:
        with urllib.request.urlopen(endpoint.rstrip("/") + "/api/tags", timeout=20) as resp:
            data = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise AdapterError(f"the model server at {endpoint} does not answer: {exc}") from None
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


def command(job: dict, model: str, prompt_file: str) -> list[str]:
    cmd = [
        *AIDER, "--model", model, "--message-file", prompt_file,
        "--yes-always", "--no-check-update", "--no-show-release-notes", "--analytics-disable",
        "--no-pretty", "--no-fancy-input", "--no-detect-urls", "--no-show-model-warnings",
        "--no-suggest-shell-commands", "--auto-commits", "--no-gitignore",
        "--map-tokens", "0",                       # no repo map: small prompts for a small model
        "--chat-history-file", str(LOGS / "aider.chat.md"),
        "--input-history-file", "/tmp/aider.input.history",
        "--encoding", "utf-8",
    ]
    if os.environ.get("CITY_EDIT_FORMAT"):
        cmd += ["--edit-format", os.environ["CITY_EDIT_FORMAT"]]
    text = "\n".join([job["title"], job["goal"], job.get("context") or "", job.get("done_criteria") or ""])
    for path in mentioned_files(text):
        cmd += ["--file", path]
    return cmd


def run(job: dict, timeout: float) -> tuple[int, list[str], dict]:
    model = os.environ.get("CITY_MODEL", "")
    endpoint = os.environ.get("CITY_MODEL_ENDPOINT", "")
    if not model:
        raise AdapterError("no model: set [model] name in the worker file")
    env = dict(os.environ)
    env.update({"LITELLM_LOCAL_MODEL_COST_MAP": "True", "AIDER_ANALYTICS": "false"})
    if endpoint:
        env["OLLAMA_API_BASE"] = endpoint
        check_model(model, endpoint)
    prompt_file = "/tmp/prompt.md"
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(build_prompt(job))
    cmd = command(job, model, prompt_file)
    progress("running aider: " + " ".join(a for a in cmd[len(AIDER):] if not a.startswith("/tmp/")))
    code, lines = run_streaming(cmd, env, timeout)
    return code, lines, {"model": model}
