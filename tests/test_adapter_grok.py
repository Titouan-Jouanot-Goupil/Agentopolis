"""The grok adapter with a fake Grok CLI: a job, the login check, token counts, a quota
stop read from `grok usage`, refused keys, the link sign-in box and the example file."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from .test_adapter import job_dirs  # noqa: F401 - the fixture
from .test_adapter_phase3 import HAS_GIT, run_job

FAKE_GROK = r'''#!/usr/bin/env python3
import json, os, sys
for key in ("XAI_API_KEY", "CURSOR_API_KEY", "AWS_ACCESS_KEY_ID"):
    assert key not in os.environ, key
args = sys.argv[1:]
if args[:1] == ["usage"]:
    used = "100" if os.environ.get("FAKE_QUOTA") else "15"
    print(f"Plan: Free\nUsage: {used}%\nNext reset: January 14, 22:48"); sys.exit(0)
assert "--always-approve" in args and "json" in args, args
prompt = args[args.index("-p") + 1]
if os.environ.get("FAKE_QUOTA"):
    print("Error: usage limit reached", file=sys.stderr); sys.exit(1)
assert "## Goal" in prompt
open("GREETING.md", "w").write("Hello from Grok\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "result": "Added GREETING.md with a greeting.",
                  "usage": {"input_tokens": 1000, "output_tokens": 34, "total_tokens": 1034}}, indent=2))
'''


@pytest.fixture
def grok(tmp_path):
    fake = tmp_path / "grok"
    fake.write_text(FAKE_GROK)
    login = tmp_path / "login"
    login.mkdir()
    return {"CITY_ADAPTER": "grok", "CITY_WORKER": "grok-free", "CITY_LOGIN_DIR": str(login),
            "CITY_GROK_BIN": f"{sys.executable} {fake}"}, login


def sign_in(login: Path) -> None:
    (login / ".grok").mkdir(exist_ok=True)
    (login / ".grok" / "auth.json").write_text(json.dumps({"cursor::session": {"key": "k", "refresh_token": "r"}}))


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_grok_job_login_tokens_quota_and_keys(job_dirs, grok):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = grok
    run_job(work, logs, env)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "not signed in" in report["error"]
    sign_in(login)
    p = run_job(work, logs, env)
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes", report
    assert report["tokens_used"] == 1034 and "Added GREETING.md" in report["summary"]
    run_job(work, logs, {**env, "FAKE_QUOTA": "1"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "quota" and report["resets_at"].endswith("22:48:00+00:00")
    run_job(work, logs, {**env, "XAI_API_KEY": "x"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "XAI_API_KEY is set" in report["error"]


def test_grok_parsers():
    from city.adapters.grok import parse_result, parse_usage

    now = datetime(2026, 12, 15, tzinfo=UTC)
    assert parse_usage("Plan: Free\nUsage: 10%\nNext reset: January 14, 22:48", now) == (
        10, "Free", "2027-01-14T22:48:00+00:00")
    assert parse_usage("nothing", now) is None
    out = ["noise", "{", '  "result": "ok",', '  "is_error": false', "}"]
    assert parse_result(out)["result"] == "ok" and parse_result(["no json"]) == {}


def test_grok_signin_link_box():
    from city.web.routes.workers import signin_prompt
    from city.workers.files import ADAPTER_SPECS

    out = "Open this URL in a browser to sign in:\n  https://cursor.com/api/auth/login?redirect_uri=%2Fx&force_authkit=1\n"
    assert signin_prompt(out) == {"kind": "link", "url": "https://cursor.com/api/auth/login?redirect_uri=%2Fx&force_authkit=1"}
    spec = ADAPTER_SPECS["grok"]
    assert spec.login and spec.network == "egress" and spec.image == "city-worker-grok:latest"


def test_grok_example_worker_file():
    from city.workers.files import load_worker_text

    src = Path(__file__).resolve().parents[1] / "ops" / "workers" / "grok-free.toml"
    if not src.exists():
        pytest.skip("ops/ is not in the app image (the deploy's throwaway stack)")
    wf = load_worker_text("grok-free", src.read_text(), str(src))
    assert not wf.errors, wf.errors
    assert wf.adapter == "grok" and wf.cost_class == "free" and wf.network == "egress"
