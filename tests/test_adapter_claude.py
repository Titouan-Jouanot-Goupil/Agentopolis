"""The claude adapter with a fake Claude Code: refused keys, the login check, a job,
a usage-limit stop, the sign-in box, and the audit-day worker file."""

import json
import sys
from pathlib import Path

import pytest

from .test_adapter import job_dirs  # noqa: F401 - the fixture
from .test_adapter_phase3 import HAS_GIT, run_job

TOKEN = "sk-ant-oat01-" + "x" * 40
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
    assert key not in os.environ, key
assert os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").startswith("sk-ant-oat01-")
args = sys.argv[1:]
assert "--dangerously-skip-permissions" in args and "json" in args, args
if os.environ.get("FAKE_QUOTA"):
    print("You've hit your session limit · resets 3pm"); sys.exit(1)
prompt = args[args.index("-p") + 1]
assert "## Goal" in prompt
open("GREETING.md", "w").write("Hello from Claude\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Added GREETING.md.",
                  "usage": {"input_tokens": 900, "output_tokens": 100}}))
'''


@pytest.fixture
def claude(tmp_path):
    fake = tmp_path / "claude"
    fake.write_text(FAKE_CLAUDE)
    login = tmp_path / "login"
    login.mkdir()
    return {"CITY_ADAPTER": "claude", "CITY_WORKER": "claude-pro", "CITY_LOGIN_DIR": str(login),
            "CITY_CLAUDE_BIN": f"{sys.executable} {fake}"}, login


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_claude_job_login_quota_and_keys(job_dirs, claude):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = claude
    run_job(work, logs, env)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "not signed in" in report["error"]
    (login / "oauth-token").write_text(TOKEN)
    p = run_job(work, logs, env)
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes" and report["tokens_used"] == 1000
    run_job(work, logs, {**env, "FAKE_QUOTA": "1"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "quota" and "usage limit" in report["error"]
    run_job(work, logs, {**env, "ANTHROPIC_API_KEY": "x"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "ANTHROPIC_API_KEY is set" in report["error"]


def test_claude_signin_box_and_worker_file():
    from city.web.routes.workers import signin_prompt
    from city.workers.files import ADAPTER_SPECS, load_worker_text

    box = signin_prompt("Browser didn't open? https://claude.ai/oauth/authorize?code=true&client_id=x\n")
    assert box == {"kind": "claude", "url": "https://claude.ai/oauth/authorize?code=true&client_id=x"}
    assert ADAPTER_SPECS["claude"].login and ADAPTER_SPECS["claude"].image == "city-worker-claude:latest"
    src = Path(__file__).resolve().parents[1] / "ops" / "workers" / "claude-pro.toml"
    if not src.exists():
        pytest.skip("ops/ is not in the app image")
    wf = load_worker_text("claude-pro", src.read_text(), str(src))
    assert not wf.errors, wf.errors
    assert wf.only_during == "audit" and wf.cost_class == "included" and wf.rank == 1
    bad = load_worker_text("x", src.read_text().replace('class = "included"', 'class = "paid"'), "x.toml")
    assert any("never paid" in e for e in bad.errors)
    bad = load_worker_text("x", src.read_text().replace('only_during  = "audit"', 'only_during = "night"'), "x.toml")
    assert any("only_during" in e for e in bad.errors)


def test_claude_codes_with_a_hash_are_accepted():
    from city.web.routes.workers import SIGNIN_PASTE_RE

    assert SIGNIN_PASTE_RE.match("jkPYXszGKOqxuPIo2rsO#Rdvda3xBN7cIOhIghYm")
    assert not SIGNIN_PASTE_RE.match("bad code <script>")


def test_token_found_when_the_screen_wraps_it():
    from city.adapters.claude import find_token

    token = "sk-ant-oat01-" + "a" * 60
    wrapped = "Your token:\n│ " + token[:30] + " │\n│ " + token[30:] + " │\nStore it safely."
    assert find_token(wrapped) == token
    assert find_token("no token here") == ""

