"""The copilot adapter with a fake Copilot CLI: a job, the not-signed-in check (the
CLI exits 0 then), token counts from --usage-output-file, refused tokens and
providers, the device sign-in box and the example worker file."""

import json
import sys
from pathlib import Path

import pytest

from .test_adapter import job_dirs  # noqa: F401 - the fixture
from .test_adapter_phase3 import HAS_GIT, run_job

FAKE_COPILOT = r'''#!/usr/bin/env python3
import json, os, sys
home = os.environ["COPILOT_HOME"]
for key in ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"):
    assert key not in os.environ, key
assert json.load(open(os.path.join(home, "settings.json")))["storeTokenPlaintext"] is True
assert os.environ.get("COPILOT_AUTO_UPDATE") == "false"
args = sys.argv[1:]
with open(os.path.join(home, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
if args[:2] == ["login", "--device-code"]:
    print("To authenticate, visit https://github.com/login/device and enter code AB12-CD34", flush=True)
    open(os.path.join(home, "config.json"), "w").write('// managed\n{"authTokens": {"h": {"token": "t"}},'
                                                     ' "loggedInUsers": [{"login": "city-bot"}]}')
    print("Signed in successfully as city-bot."); sys.exit(0)
assert "-p" in args and "--allow-all-tools" in args, args
if not os.path.exists(os.path.join(home, "config.json")):
    print("Error: No authentication information found.\n  - Start 'copilot' and run the '/login' command"); sys.exit(0)
if os.environ.get("FAKE_QUOTA"):
    print("Error: You have used up your monthly limit of AI credits. quota exceeded", file=sys.stderr); sys.exit(1)
prompt = args[args.index("-p") + 1]
assert "## Goal" in prompt
open("GREETING.md", "w").write("Hello from Copilot\n")
print("Added GREETING.md with a greeting.\n")
print("Changes    +1 -0\nAI Credits 0.13 (5s)\nTokens     up 42.0k")
usage = args[args.index("--usage-output-file") + 1]
json.dump({"modelMetrics": {"m": {"usage": {"inputTokens": 1000, "outputTokens": 25}}}}, open(usage, "w"))
'''


@pytest.fixture
def copilot(tmp_path):
    fake = tmp_path / "copilot"
    fake.write_text(FAKE_COPILOT)
    login = tmp_path / "login"
    login.mkdir()
    return {"CITY_ADAPTER": "copilot", "CITY_WORKER": "copilot-free", "CITY_LOGIN_DIR": str(login),
            "CITY_COPILOT_BIN": f"{sys.executable} {fake}"}, login


def sign_in(login: Path) -> None:
    (login / "config.json").write_text('// managed\n{"authTokens": {"h": {"token": "t"}}, "loggedInUsers": [{"login": "bot"}]}')


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_copilot_job_login_check_tokens_and_quota(job_dirs, copilot):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = copilot
    run_job(work, logs, env)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "not signed in" in report["error"]
    sign_in(login)
    p = run_job(work, logs, env)
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes", report
    assert report["tokens_used"] == 1025 and "Added GREETING.md" in report["summary"]
    assert "AI Credits" not in report["summary"]
    run_job(work, logs, {**env, "FAKE_QUOTA": "1"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "quota" and "AI-credit" in report["error"]
    run_job(work, logs, {**env, "GH_TOKEN": "x"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "GH_TOKEN is set" in report["error"]


def test_copilot_login_and_config_parsing(tmp_path, copilot, monkeypatch):
    env, login = copilot
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CITY_LOGS", str(tmp_path))
    from city.adapters import common, copilot as adapter

    monkeypatch.setattr(common, "LOGS", tmp_path)
    monkeypatch.setattr(adapter, "COPILOT", [sys.executable, str(tmp_path / "copilot")])
    assert adapter.signed_in_as(login) is None
    result = adapter.login()
    assert result["ok"] is True and adapter.signed_in_as(login) == "city-bot"
    assert adapter.login()["already"] is True
    (login / "config.json").write_text("// broken {")
    assert adapter.signed_in_as(login) is None


def test_github_device_signin_box():
    from city.web.routes.workers import signin_prompt
    from city.workers.files import ADAPTER_SPECS

    out = "To authenticate, visit https://github.com/login/device and enter code BD8E-74A3\nWaiting for authorization..."
    assert signin_prompt(out) == {"kind": "github", "url": "https://github.com/login/device", "code": "BD8E-74A3",
                                  "expires": None}
    assert signin_prompt(out + "\nSigned in successfully as bot.") is None
    spec = ADAPTER_SPECS["copilot"]
    assert spec.login and spec.network == "egress" and spec.image == "city-worker-copilot:latest"


def test_copilot_example_worker_file():
    from city.workers.files import load_worker_text

    src = Path(__file__).resolve().parents[1] / "ops" / "workers" / "copilot-free.toml"
    if not src.exists():
        pytest.skip("ops/ is not in the app image (the deploy's throwaway stack)")
    wf = load_worker_text("copilot-free", src.read_text(), str(src))
    assert not wf.errors, wf.errors
    assert wf.adapter == "copilot" and wf.cost_class == "free" and wf.network == "egress"


def test_only_a_chat_question_may_open_any_web_page(monkeypatch, tmp_path):
    from city.adapters import copilot as adapter

    monkeypatch.delenv("CITY_FILES_DIR", raising=False)
    assert "--allow-all-urls" not in adapter.base_cmd("a job", tmp_path / "u.json")
    monkeypatch.setenv("CITY_FILES_DIR", "/files")               # set for chat jobs only (city/dispatcher/job_runs.py)
    assert "--allow-all-urls" in adapter.base_cmd("a question", tmp_path / "u.json")
