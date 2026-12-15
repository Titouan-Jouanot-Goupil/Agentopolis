"""The kiro adapter with a fake Kiro CLI: a job, the login check, a quota stop read
from `/usage`, refused keys, the spinner-free sign-in, the AWS device box and the
example worker file."""

import json
import sys
from pathlib import Path

import pytest

from .test_adapter import job_dirs  # noqa: F401 - the fixture
from .test_adapter_phase3 import HAS_GIT, run_job

FAKE_KIRO = r'''#!/usr/bin/env python3
import json, os, sys
home = os.environ["HOME"]
for key in ("KIRO_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
    assert key not in os.environ, key
args = sys.argv[1:]
with open(os.path.join(home, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
db = os.path.join(home, ".local", "share", "kiro-cli", "data.sqlite3")
if args[:1] == ["settings"]:
    sys.exit(0)
if args[:1] == ["whoami"]:
    if os.path.exists(db):
        print("Logged in with Builder ID"); sys.exit(0)
    print("Not logged in"); sys.exit(1)
if args[:1] == ["login"]:
    assert "--use-device-flow" in args and "free" in args
    print("Confirm the following code in the browser\nCode: TTMT-DSRC\n")
    print("Open this URL: https://view.awsapps.com/start/#/device?user_code=TTMT-DSRC", flush=True)
    sys.stdout.write("▰▱▱ Logging in...\r▰▰▱ Logging in...\r" * 50)
    os.makedirs(os.path.dirname(db), exist_ok=True)
    open(db, "w").write("x")
    print("\nLogged in"); sys.exit(0)
assert args[:3] == ["chat", "--no-interactive", "--trust-all-tools"] or args == ["chat", "--no-interactive", "/usage"], args
if args[-1] == "/usage":
    used = "50" if os.environ.get("FAKE_QUOTA") else "1.5"
    print(f"Estimated Usage | resets on 2027-01-01 | KIRO FREE\nCredits ({used} of 50 covered in plan), 3%"); sys.exit(0)
if os.environ.get("FAKE_QUOTA"):
    print("Error: request failed", file=sys.stderr); sys.exit(1)
assert "## Goal" in args[-1]
open("GREETING.md", "w").write("Hello from Kiro\n")
print("[tool] Write File\n[tool] status: Completed\nAdded GREETING.md with a greeting.")
'''


@pytest.fixture
def kiro(tmp_path):
    fake = tmp_path / "kiro-cli"
    fake.write_text(FAKE_KIRO)
    login = tmp_path / "login"
    login.mkdir()
    return {"CITY_ADAPTER": "kiro", "CITY_WORKER": "kiro-free", "CITY_LOGIN_DIR": str(login),
            "CITY_KIRO_BIN": f"{sys.executable} {fake}"}, login


def sign_in(login: Path) -> None:
    db = login / ".local" / "share" / "kiro-cli" / "data.sqlite3"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_text("x")


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_kiro_job_login_quota_and_keys(job_dirs, kiro):  # noqa: F811
    work, logs, _ = job_dirs
    env, login = kiro
    run_job(work, logs, env)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "not signed in" in report["error"]
    sign_in(login)
    p = run_job(work, logs, env)
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes", report
    assert "Added GREETING.md" in report["summary"] and "[tool]" not in report["summary"]
    run_job(work, logs, {**env, "FAKE_QUOTA": "1"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "quota" and report["resets_at"].startswith("2027-01-01")
    run_job(work, logs, {**env, "KIRO_API_KEY": "x"})
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "KIRO_API_KEY is set" in report["error"]


def test_kiro_login_drops_the_spinner(tmp_path, kiro, monkeypatch, capsys):
    env, login = kiro
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    from city.adapters import kiro as adapter

    monkeypatch.setattr(adapter, "KIRO", [sys.executable, str(tmp_path / "kiro-cli")])
    result = adapter.login()
    out = capsys.readouterr().out
    assert result["ok"] is True and "TTMT-DSRC" in out and "Logging in" not in out
    assert adapter.login()["already"] is True
    assert adapter.parse_usage("Credits (0.04 of 50 covered in plan) resets on 2027-01-01") == (0.04, 50.0, "2027-01-01")
    assert adapter.parse_usage("nothing") is None


def test_aws_device_signin_box():
    from city.web.routes.workers import signin_prompt
    from city.workers.files import ADAPTER_SPECS

    out = "Code: TTMT-DSRC\nOpen this URL: https://view.awsapps.com/start/#/device?user_code=TTMT-DSRC\n"
    box = signin_prompt(out)
    assert box["kind"] == "aws" and box["code"] == "TTMT-DSRC" and box["url"].endswith("user_code=TTMT-DSRC")
    assert signin_prompt(out + "Logged in") is None
    spec = ADAPTER_SPECS["kiro"]
    assert spec.login and spec.network == "egress" and spec.image == "city-worker-kiro:latest"


def test_kiro_example_worker_file():
    from city.workers.files import load_worker_text

    src = Path(__file__).resolve().parents[1] / "ops" / "workers" / "kiro-free.toml"
    if not src.exists():
        pytest.skip("ops/ is not in the app image (the deploy's throwaway stack)")
    wf = load_worker_text("kiro-free", src.read_text(), str(src))
    assert not wf.errors, wf.errors
    assert wf.adapter == "kiro" and wf.cost_class == "free" and wf.network == "egress"


def test_every_adapter_with_a_login_has_relogin_steps():
    from city.workers.files import ADAPTER_SPECS
    from city.workers.login_steps import looks_signed_out, steps_for

    for name, spec in ADAPTER_SPECS.items():
        if spec.login:
            assert len(steps_for(name)) >= 2, f"no 'How to log in again' steps for {name}"
    assert looks_signed_out("Kiro is not signed in: press Log in on the Workers page")
    assert looks_signed_out(None, "Copilot is not signed in") and not looks_signed_out("quota reached", None)
