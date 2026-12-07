"""The adapter inside a job container, with a fake aider instead of the real one."""

import json
import os
import subprocess
import sys

import pytest

from city.projects.gittask import run as gitrun

pytestmark = pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                                reason="no git")

FAKE_AIDER = """#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
msg = open(args[args.index("--message-file") + 1]).read()
assert "## Goal" in msg and "--yes-always" in args and "--model" in args
print("fake aider: writing GREETING.md")
open("GREETING.md", "w").write("Hello from the city\\n")
if os.environ.get("FAKE_COMMIT") == "1":
    subprocess.run(["git", "add", "GREETING.md"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add greeting"], check=True)
print("Summary: added GREETING.md")
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


@pytest.fixture
def job_dirs(tmp_path, monkeypatch):
    from city.projects import gittask

    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(root))
    pdir = str(root / "demo")
    gitrun({"op": "init", "project_dir": pdir})
    prep = gitrun({"op": "prepare", "project_dir": pdir, "job_id": 3, "branch": "job/3-greet",
                   "default_branch": "main"})
    logs = root / "demo" / "logs" / "3"
    (logs / "job.json").write_text(json.dumps({
        "id": 3, "title": "Greet", "goal": "Write GREETING.md", "context": "", "done_criteria": "",
        "branch": "job/3-greet", "base_commit": prep["base_commit"], "attempt": 1,
    }))
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER)
    fake.chmod(0o755)
    return root / "demo" / "work" / "3", logs, fake


def run_adapter(work, logs, fake, **extra):
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {"PATH": os.environ["PATH"], "HOME": str(logs.parent / "home"), "CITY_WORK": str(work),
           "CITY_LOGS": str(logs), "CITY_ADAPTER": "aider", "CITY_WORKER": "test", "CITY_MODEL": "ollama_chat/x",
           "CITY_AIDER_BIN": f"{sys.executable} {fake}", "PYTHONPATH": repo_root, "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", **extra}
    p = subprocess.run([sys.executable, "-m", "city.adapters"], cwd=work, env=env, capture_output=True, text=True,
                       timeout=60)
    return p


def test_report_with_leftover_changes_committed(job_dirs):
    work, logs, fake = job_dirs
    p = run_adapter(work, logs, fake)
    assert p.returncode == 0, p.stderr
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "changes" and report["exit_code"] == 0
    assert report["commits"] == 1          # the adapter committed what aider left
    assert report["files"] == [{"path": "GREETING.md", "added": 1, "deleted": 0}]
    assert "Summary: added GREETING.md" in report["summary"]
    assert (logs / "REPORT.md").read_text().startswith("# Report: job 3")
    assert "fake aider: writing GREETING.md" in (logs / "progress.log").read_text()


def test_cli_error_still_writes_a_report(job_dirs):
    work, logs, fake = job_dirs
    p = run_adapter(work, logs, fake, FAKE_EXIT="2", FAKE_COMMIT="1")
    assert p.returncode == 0
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and report["exit_code"] == 2 and report["commits"] == 1


def test_missing_model_server_is_unreachable(job_dirs):
    """A model server that does not answer is a lost network, not the job's fault:
    outcome unreachable, with a handoff, and the dispatcher gives the job back."""
    work, logs, fake = job_dirs
    p = run_adapter(work, logs, fake, CITY_MODEL_ENDPOINT="http://127.0.0.1:9")
    assert p.returncode == 0
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "unreachable" and "does not answer" in report["unreachable_message"]
    assert report["handoff"]


def test_claude_adapter_refuses_an_api_key(job_dirs):
    work, logs, fake = job_dirs
    fake_key = {"ANTHROPIC_API_KEY": "x"}     # any value: the adapter must refuse before using it
    run_adapter(work, logs, fake, CITY_ADAPTER="claude", **fake_key)
    report = json.loads((logs / "report.json").read_text())
    assert report["outcome"] == "error" and "ANTHROPIC_API_KEY" in report["error"]
