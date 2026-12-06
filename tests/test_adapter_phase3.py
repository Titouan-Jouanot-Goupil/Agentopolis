"""Phase 3 adapters: the codex adapter with a fake Codex CLI, and the test and
login modes of python -m city.adapters (fake CLIs and a fake ollama server)."""

import json
import os
import re
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from .test_adapter import job_dirs  # noqa: F401 - the fixture

REPO = Path(__file__).resolve().parents[1]
HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0

FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
home = os.environ["CODEX_HOME"]
args = sys.argv[1:]
auth = os.path.join(home, "auth.json")
for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"):
    assert key not in os.environ, key
if args[:2] == ["login", "status"]:
    if not os.path.exists(auth):
        print("Not logged in", file=sys.stderr); sys.exit(1)
    kind = open(auth).read().strip()
    print("Logged in using ChatGPT" if kind == "chatgpt" else "API key configured - sk-proj-***", file=sys.stderr)
    sys.exit(0)
if args[:2] == ["login", "--device-auth"]:
    assert os.environ.get("NO_COLOR") == "1"
    print("Welcome to Codex [v\x1b[90m0.172.0\x1b[0m]\n\x1b[90mOpenAI's command-line coding agent\x1b[0m\n")
    print("1. Open this link in your browser and sign in to your account\n"
          "   \x1b[94mhttps://auth.example.com/codex/device\x1b[0m\n")
    print("2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m\n   \x1b[94mABCD-1234\x1b[0m", flush=True)
    open(auth, "w").write("chatgpt")
    sys.exit(0)
assert args[0] == "exec", args
config = open(os.path.join(home, "config.toml")).read()
assert 'forced_login_method = "chatgpt"' in config and 'persistence = "none"' in config
with open(os.path.join(home, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
last = args[args.index("--output-last-message") + 1]
if os.environ.get("FAKE_QUOTA"):
    print("ERROR: You've hit your usage limit. Try again in 3 hours.", file=sys.stderr); sys.exit(1)
if args[-1] == "-":
    prompt = sys.stdin.read()
    assert "## Goal" in prompt
    open("GREETING.md", "w").write("Hello from Codex\n")
    print("codex: wrote GREETING.md")
    open(last, "w").write("Added GREETING.md with a greeting.")
else:
    assert "cat city-check.txt" in args[-1]
    if os.environ.get("FAKE_NO_HOST"):
        print("ERROR codex_core::tools::router: error=failed to spawn code-mode host"
              " /usr/local/bin/codex-code-mode-host: host executable was not found", file=sys.stderr)
        open(last, "w").write("I could not run the command."); sys.exit(0)
    open(last, "w").write(os.environ.get("FAKE_ANSWER") or open("city-check.txt").read().strip())
'''

FAKE_AIDER_TEST = r'''#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("aider 0.86.2"); sys.exit(0)
assert "--message" in args and "--no-git" in args
if os.environ.get("FAKE_QUOTA"):
    print("litellm.RateLimitError: 429 Resource exhausted"); sys.exit(1)
print("Aider v0.86.2")
print("Tokens: 1.2k sent, 42 received. Cost: $0.0010 message, $0.0030 session.")
print(os.environ.get("FAKE_ANSWER", "42"))
'''


def base_env(tmp: Path, **extra) -> dict:
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp / "home"), "PYTHONPATH": str(REPO),
           "CITY_LOGS": str(tmp / "logs"), "GIT_CONFIG_GLOBAL": "/dev/null"}
    env.update(extra)
    return env


@pytest.fixture
def codex(tmp_path):
    fake = tmp_path / "codex"
    fake.write_text(FAKE_CODEX)
    login = tmp_path / "login"
    login.mkdir()
    return {"CITY_ADAPTER": "codex", "CITY_WORKER": "codex-free", "CITY_LOGIN_DIR": str(login),
            "CITY_CODEX_BIN": f"{sys.executable} {fake}"}, login


def mode(mode_name: str, env: dict, cwd: Path) -> tuple[int, dict | None, str]:
    p = subprocess.run([sys.executable, "-m", "city.adapters", mode_name], cwd=cwd, env=env, capture_output=True,
                       text=True, timeout=60)
    result = None
    for line in reversed(p.stdout.splitlines()):
        if line.startswith("CITY-RESULT "):
            result = json.loads(line[len("CITY-RESULT "):])
            break
        if line.startswith("CITY-ERROR "):
            result = {"city_error": line[len("CITY-ERROR "):]}
            break
    return p.returncode, result, p.stdout + p.stderr


def calls(login: Path) -> list[list[str]]:
    f = login / "calls.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


# ---------- login and test modes ----------

def test_codex_login_shows_the_device_code_then_stays_signed_in(tmp_path, codex):
    env, login = codex
    code, result, out = mode("login", base_env(tmp_path, **env), tmp_path)
    assert code == 0 and result == {"ok": True, "logged_in": True, "exit_code": 0, "seconds": result["seconds"]}
    assert "https://auth.example.com/codex/device" in out and "ABCD-1234" in out
    assert "\x1b" not in out and "[90m" not in out                  # the colors are gone
    assert 'forced_login_method = "chatgpt"' in (login / "config.toml").read_text()
    code, result, out = mode("login", base_env(tmp_path, **env), tmp_path)
    assert result["already"] is True and "ABCD" not in out


def test_codex_test_needs_a_chatgpt_login(tmp_path, codex):
    env, login = codex
    code, result, _ = mode("test", base_env(tmp_path, **env), tmp_path)
    assert code == 1 and "not signed in with ChatGPT" in result["city_error"]
    (login / "auth.json").write_text("apikey")
    code, result, _ = mode("test", base_env(tmp_path, **env), tmp_path)
    assert code == 1 and "API key, which would be billed" in result["city_error"]
    assert calls(login) == []                                     # codex exec never ran


def test_codex_test_runs_a_command_like_a_job(tmp_path, codex):
    """The answer is a random code that only a shell command can read: a broken
    command tool (no code-mode host in the image) fails the test."""
    env, login = codex
    (login / "auth.json").write_text("chatgpt")
    code, result, _ = mode("test", base_env(tmp_path, **env), tmp_path)
    assert code == 0 and result["ok"] is True and re.fullmatch(r"city-[0-9a-f]{8}", result["answer"])
    assert "shell command" in result["question"] and "container sandbox" in result["question"]
    code, again, _ = mode("test", base_env(tmp_path, **env), tmp_path)
    assert again["answer"] != result["answer"]                                  # a new code each time
    args = calls(login)[0]
    assert args[:2] == ["exec", "--color"] and "--ephemeral" in args
    assert "--dangerously-bypass-approvals-and-sandbox" in args                 # the job's own sandbox setting
    code, result, _ = mode("test", base_env(tmp_path, CITY_OPTIONS='{"sandbox": "codex"}', **env), tmp_path)
    assert calls(login)[-1][calls(login)[-1].index("--sandbox") + 1] == "workspace-write"
    code, result, _ = mode("test", base_env(tmp_path, FAKE_ANSWER="42", **env), tmp_path)
    assert code == 1 and result["ok"] is False and "commands do not work" in result["error"]
    code, result, _ = mode("test", base_env(tmp_path, FAKE_NO_HOST="1", **env), tmp_path)
    assert result["ok"] is False and "codex-code-mode-host is missing" in result["error"]
    code, result, _ = mode("test", base_env(tmp_path, FAKE_QUOTA="1", **env), tmp_path)
    assert result["ok"] is False and result["quota"] is True and "usage limit" in result["error"]


@pytest.mark.parametrize("key", ["OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"])
def test_codex_refuses_any_api_key(tmp_path, codex, key):
    env, login = codex
    (login / "auth.json").write_text("chatgpt")
    fake_key = {key: "x"}             # any value: the adapter must refuse before Codex starts
    code, result, _ = mode("test", base_env(tmp_path, **env, **fake_key), tmp_path)
    assert code == 1 and f"{key} is set" in result["city_error"]
    assert calls(login) == []


def test_aider_test_asks_ollama_directly(tmp_path):
    answers = {"text": "42"}

    class Ollama(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = json.dumps({"models": [{"name": "qwen2.5-coder:3b"}]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert req["model"] == "qwen2.5-coder:3b" and "17 + 25" in req["prompt"]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"response": answers["text"]}).encode())

    server = HTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER_TEST)
    env = base_env(tmp_path, CITY_ADAPTER="aider", CITY_MODEL="ollama_chat/qwen2.5-coder:3b",
                   CITY_MODEL_ENDPOINT=f"http://127.0.0.1:{server.server_port}",
                   CITY_AIDER_BIN=f"{sys.executable} {fake}")
    try:
        code, result, _ = mode("test", env, tmp_path)
        assert code == 0 and result["ok"] is True and result["version"] == "aider 0.86.2"
        answers["text"] = "The answer is 41."
        code, result, _ = mode("test", env, tmp_path)
        assert code == 1 and result["ok"] is False and "41" in result["error"]
        missing = {**env, "CITY_MODEL": "ollama_chat/llama3:8b"}
        code, result, _ = mode("test", missing, tmp_path)
        assert code == 1 and "not pulled" in result["city_error"]
    finally:
        server.shutdown()


def test_aider_test_with_a_remote_model_reports_cost_and_quota(tmp_path):
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER_TEST)
    env = base_env(tmp_path, CITY_ADAPTER="aider", CITY_MODEL="gemini/gemini-flash",
                   CITY_AIDER_BIN=f"{sys.executable} {fake}")
    code, result, _ = mode("test", env, tmp_path)
    assert code == 0 and result["ok"] is True and result["cost_eur"] == 0.003    # "42 received" is not the answer
    code, result, _ = mode("test", {**env, "FAKE_ANSWER": "forty"}, tmp_path)
    assert result["ok"] is False
    code, result, _ = mode("test", {**env, "FAKE_QUOTA": "1"}, tmp_path)
    assert result["ok"] is False and result["quota"] is True


def test_unknown_mode_and_adapter(tmp_path):
    p = subprocess.run([sys.executable, "-m", "city.adapters", "fly"], env=base_env(tmp_path), capture_output=True,
                       text=True, timeout=30)
    assert p.returncode == 2
    code, result, _ = mode("test", base_env(tmp_path, CITY_ADAPTER="magic"), tmp_path)
    assert code == 1 and "unknown adapter" in result["city_error"]


# ---------- a job with the codex adapter ----------

def run_job(work, logs, env: dict):
    full = {"PATH": os.environ["PATH"], "HOME": str(logs.parent / "home"), "CITY_WORK": str(work),
            "CITY_LOGS": str(logs), "PYTHONPATH": str(REPO), "GIT_CONFIG_GLOBAL": "/dev/null", **env}
    return subprocess.run([sys.executable, "-m", "city.adapters"], cwd=work, env=full, capture_output=True,
                          text=True, timeout=60)


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_codex_job_writes_a_report(job_dirs, codex):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = codex
    (login / "auth.json").write_text("chatgpt")
    p = run_job(work, logs, env)
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes" and report["commits"] == 1, report
    assert report["summary"] == "Added GREETING.md with a greeting."          # Codex's last message
    (args,) = calls(login)
    assert "--dangerously-bypass-approvals-and-sandbox" in args and args[-1] == "-"   # default: container sandbox


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_codex_job_options_quota_and_missing_login(job_dirs, codex):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = codex
    p = run_job(work, logs, env)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "not signed in with ChatGPT" in report["error"]
    (login / "auth.json").write_text("chatgpt")
    run_job(work, logs, {**env, "CITY_OPTIONS": '{"sandbox": "codex"}', "CITY_MODEL": "gpt-5-codex",
                         "FAKE_QUOTA": "1"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "quota" and "usage limit" in report["error"] and report["quota"] is True
    assert report["resets_at"] and "hit your usage limit" in report["quota_message"]
    reset = datetime.fromisoformat(report["resets_at"])
    assert timedelta(hours=2, minutes=59) < reset - datetime.now(UTC) <= timedelta(hours=3)
    args = calls(login)[-1]
    assert args[args.index("--sandbox") + 1] == "workspace-write" and args[args.index("--model") + 1] == "gpt-5-codex"
    fake_key = {"OPENAI_API_KEY": "x"}
    run_job(work, logs, {**env, **fake_key})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "OPENAI_API_KEY is set" in report["error"]


# ---------- terminal colors ----------

def test_strip_ansi():
    from city.adapters.common import strip_ansi

    assert strip_ansi("Welcome to Codex [v\x1b[90m0.172.0\x1b[0m]") == "Welcome to Codex [v0.172.0]"
    assert strip_ansi("\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\ \x1b]0;title\x07done") == "link done"
    assert strip_ansi("a\x1b(Bb\x9b31mc\x1b[?25l\x1b[2K\rd\x00e\x7f") == "abcde"
    assert strip_ansi("tabs\tand\nnewlines stay, so does é and 😀") == "tabs\tand\nnewlines stay, so does é and 😀"


def test_dispatcher_log_tail_has_no_colors():
    from city.dispatcher.service import tail_lines

    assert tail_lines("\x1b[32mok\x1b[0m\r\nprogress 10%\rprogress 100%\n") == "ok\nprogress 10%\nprogress 100%"
