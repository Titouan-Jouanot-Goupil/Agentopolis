"""The antigravity adapter with a fake Antigravity CLI: a job, a quota stop read from
`antigravity usage`, the test mode, the Google sign-in with a pasted code, and the
Workers page's sign-in box."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

from .test_adapter import job_dirs  # noqa: F401 - the fixture
from .test_adapter_phase3 import HAS_GIT, mode, run_job

FAKE_AGY = r'''#!/usr/bin/env python3
import json, os, sys
home = os.environ["HOME"]
token = os.path.join(home, ".gemini", "antigravity-cli", "antigravity-oauth-token")
for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
    assert key not in os.environ, key
args = sys.argv[1:]
with open(os.path.join(home, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
if args[:2] == ["login", "--status"]:
    if os.path.exists(token):
        print("Signed in as city@example.invalid (Google OAuth)."); sys.exit(0)
    print("Not signed in."); sys.exit(1)
if args[:2] == ["login", "--no-browser"]:
    print("Open this URL in a browser to sign in with Google:\n\n"
          "  https://accounts.google.com/o/oauth2/auth?client_id=x&state=y\n", flush=True)
    print("Paste the authorization code (or full callback URL) and press Enter: ", end="", flush=True)
    code = sys.stdin.readline().strip()
    if code != "4/0good":
        print("invalid code"); sys.exit(1)
    os.makedirs(os.path.dirname(token), exist_ok=True)
    open(token, "w").write("t")
    print("Signed in as city@example.invalid."); sys.exit(0)
if args[:1] == ["usage"]:
    left = "0" if os.environ.get("FAKE_QUOTA") else "87"
    print(f"Gemini Models\tWeekly Limit Remaining\t{left}%\t2026-12-19T20:07:54Z"); sys.exit(0)
assert "-p" in args and "--dangerously-skip-permissions" in args and "json" in args, args
prompt = args[args.index("-p") + 1]
if os.environ.get("FAKE_QUOTA"):
    print("Error: request failed", file=sys.stderr); sys.exit(1)
if "cat city-check.txt" in prompt:
    answer = open("city-check.txt").read().strip()
else:
    assert "## Goal" in prompt
    open("GREETING.md", "w").write("Hello from Antigravity\n")
    answer = "Added GREETING.md with a greeting."
print(json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": answer + "\n", "num_turns": 1,
                  "usage": {"input_tokens": 1200, "output_tokens": 34, "total_tokens": 1234}}))
'''


@pytest.fixture
def agy(tmp_path):
    fake = tmp_path / "antigravity"
    fake.write_text(FAKE_AGY)
    login = tmp_path / "login"
    login.mkdir()
    env = {"CITY_ADAPTER": "antigravity", "CITY_WORKER": "antigravity-free", "CITY_LOGIN_DIR": str(login),
           "CITY_ANTIGRAVITY_BIN": f"{sys.executable} {fake}", "CITY_SIGNIN_CODE_FILE": str(tmp_path / "code")}
    return env, login


def sign_in(login: Path) -> None:
    token = login / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("t")


def calls(login: Path) -> list[list[str]]:
    f = login / "calls.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_antigravity_job_writes_a_report(job_dirs, agy):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = agy
    p = run_job(work, logs, env)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "not signed in" in report["error"]
    sign_in(login)
    p = run_job(work, logs, {**env, "CITY_MODEL": "gemini-4-hydrogen-high"})
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes", report
    assert report["files"] == [{"path": "GREETING.md", "added": 1, "deleted": 0}]
    assert "Added GREETING.md" in report["summary"] and report["tokens_used"] == 1234
    args = calls(login)[-1]
    assert args[args.index("--model") + 1] == "gemini-4-hydrogen-high" and "--print-timeout" in args


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_antigravity_quota_reads_the_weekly_reset_and_refuses_api_keys(job_dirs, agy):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = agy
    sign_in(login)
    run_job(work, logs, {**env, "FAKE_QUOTA": "1"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "quota" and report["quota"] is True
    assert report["resets_at"].startswith("2026-12-19T20:07:54") and "weekly" in report["quota_message"]
    run_job(work, logs, {**env, "GEMINI_API_KEY": "x"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "GEMINI_API_KEY is set" in report["error"]


def test_antigravity_test_mode_reads_the_code_from_a_file(tmp_path, agy):
    env, login = agy
    sign_in(login)
    from .test_adapter_phase3 import REPO
    import os

    (tmp_path / "logs").mkdir()
    full = {"PATH": os.environ["PATH"], "PYTHONPATH": str(REPO), "CITY_LOGS": str(tmp_path / "logs"), **env}
    code, result, out = mode("test", full, tmp_path)
    assert code == 0 and result["ok"] is True, out
    assert result["answer"].startswith("city-") and result["weekly_left"].startswith("87%")


def test_antigravity_login_types_the_pasted_code(tmp_path, agy, monkeypatch):
    env, login = agy
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    from city.adapters import antigravity

    monkeypatch.setattr(antigravity, "AGY", [sys.executable, str(tmp_path / "antigravity")])
    monkeypatch.setattr(antigravity, "CODE_FILE", tmp_path / "code")

    def paste():
        time.sleep(1.5)
        (tmp_path / "code").write_text("4/0good\n")

    threading.Thread(target=paste, daemon=True).start()
    result = antigravity.login(wait_seconds=20, poll=0.2)
    assert result["ok"] is True and result["logged_in"] is True
    assert antigravity.login()["already"] is True
    nothing = tmp_path / "login2"
    nothing.mkdir()
    monkeypatch.setenv("CITY_LOGIN_DIR", str(nothing))
    result = antigravity.login(wait_seconds=1, poll=0.2)
    assert result["ok"] is False and "no code was pasted" in result["error"]


def test_usage_and_result_parsing():
    from city.adapters.antigravity import parse_result, parse_usage, prompt_args

    assert parse_usage("Gemini Models\tWeekly Limit Remaining\t0%\t2026-12-19T20:07:54Z") == (0, "2026-12-19T20:07:54Z")
    assert parse_usage("nothing") is None
    assert parse_result(["noise", '{"status": "SUCCESS", "response": "ok"}'])["response"] == "ok"
    assert parse_result(["not json {"]) == {}
    assert prompt_args("short")[:2] == ["-p", "short"]


def test_google_signin_box_and_worker_file():
    from city.web.routes.workers import SIGNIN_PASTE_RE, signin_prompt
    from city.workers.files import ADAPTER_SPECS

    out = "Open this URL in a browser to sign in with Google:\n  https://accounts.google.com/o/oauth2/auth?client_id=x&state=y\n"
    assert signin_prompt(out) == {"kind": "google", "url": "https://accounts.google.com/o/oauth2/auth?client_id=x&state=y"}
    assert signin_prompt(out + "\nCode received, checking it...") is None
    assert SIGNIN_PASTE_RE.match("4/0Abco6UnwmNVxoVtbKe61TiCQ")
    assert SIGNIN_PASTE_RE.match("https://antigravity.google/oauth-callback?code=4%2F0Ab&state=y")
    assert not SIGNIN_PASTE_RE.match("bad code <script>")
    spec = ADAPTER_SPECS["antigravity"]
    assert spec.login and spec.network == "egress" and spec.image == "city-worker-antigravity:latest"


def test_example_worker_file_parses(tmp_path):
    from city.workers.files import load_worker_text

    src = Path(__file__).resolve().parents[1] / "ops" / "workers" / "antigravity-free.toml"
    if not src.exists():
        pytest.skip("ops/ is not in the app image (the deploy's throwaway stack)")
    wf = load_worker_text("antigravity-free", src.read_text(), str(src))
    assert not wf.errors, wf.errors
    assert wf.adapter == "antigravity" and wf.cost_class == "free" and wf.network == "egress"
    bad = load_worker_text("x", src.read_text().replace('network      = "egress"', 'network = "none"'), "x.toml")
    assert any("egress" in e for e in bad.errors)


def test_worker_images_never_import_the_job_repo():
    """A job's repo can hold its own city/ package (the city's own repo): the
    entry point must not put the working directory first on sys.path."""
    root = Path(__file__).resolve().parents[1] / "images"
    if not root.exists():
        pytest.skip("images/ is not in the app image")
    for dockerfile in root.glob("worker-*/Dockerfile"):
        assert 'ENTRYPOINT ["python", "-P", "-m", "city.adapters"]' in dockerfile.read_text(), dockerfile
