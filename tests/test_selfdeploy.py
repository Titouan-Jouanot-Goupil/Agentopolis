"""Nightly self-deploy: fast-forward /srv/city/app to the city's own project's branch,
never over local work, never retrying a failed commit; revert; the fix job."""

import asyncio
import subprocess
from pathlib import Path

import pytest

from city.security import selfdeploy

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = pytest.mark.skipif(not HAS_GIT, reason="no git")
ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"}


def git(cwd: Path, *args: str) -> str:
    import os
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, **ENV}).stdout.strip()


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    import os
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)

    async def run_sync(cmd, *, cwd=None, timeout=600, **_):
        # Plain subprocess.run: asyncio's child watchers would add threads under the container's pids limit.
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, **ENV})
        return p.returncode, p.stdout + p.stderr

    monkeypatch.setattr(selfdeploy, "run", run_sync)
    project = tmp_path / "project"
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    first = commit(project, "a")
    app = tmp_path / "app"
    git(tmp_path, "clone", "-q", str(project), str(app))
    return project, app, first


def ff(project, app, state=None, **kw):
    return asyncio.run(selfdeploy.fast_forward(project, "main", state, workdir=app, **kw))


def test_up_to_date_then_fast_forward_then_revert(repos):
    project, app, first = repos
    r = ff(project, app)
    assert not r.applied and not r.notice and "already runs" in r.lines[-1]
    second = commit(project, "b")
    r = ff(project, app)
    assert r.applied and r.previous == first and r.target == second
    assert git(app, "rev-parse", "HEAD") == second
    ok, _ = asyncio.run(selfdeploy.revert(first, workdir=app))
    assert ok and git(app, "rev-parse", "HEAD") == first


def test_failed_commit_is_not_retried(repos):
    project, app, _ = repos
    second = commit(project, "b")
    r = ff(project, app, {"failed": second})
    assert not r.applied and "failed to deploy before" in r.lines[-1]


def test_local_commits_dirty_tree_and_pause_block(repos):
    project, app, _ = repos
    commit(project, "b")
    commit(app, "local")
    r = ff(project, app)
    assert not r.applied and "commits that the project's branch lacks" in r.notice
    git(app, "reset", "-q", "--hard", "HEAD~1")
    (app / "a").write_text("dirty")
    assert "uncommitted" in ff(project, app).notice
    assert not ff(project, app, paused=True).applied and not ff(project, app, patch_running=True).applied


def test_fix_job_carries_the_log():
    job = selfdeploy.fix_job("abcdef1234567890", "line\nFAILED tests/x.py::y")
    assert job["title"] == "Self-deploy failed at abcdef1234: fix"
    assert "FAILED tests/x.py::y" in job["context"] and "FULL suite" in job["done_criteria"]


def test_publish_refuses_bad_or_foreign_commits(tmp_path, monkeypatch):
    from city.projects import gittask

    root = tmp_path / "projects"
    repo = root / "city-self" / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "a")
    git(repo, "checkout", "-qb", "side")
    side = commit(repo, "b")
    git(repo, "checkout", "-q", "main")
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(root))
    spec = {"project_dir": str(root / "city-self"), "url": "https://github.com/owner/repo.git",
            "allowed_hosts": ["github.com"], "default_branch": "main"}
    with pytest.raises(gittask.TaskError, match="full commit id"):
        gittask.op_publish({**spec, "commit": "abc"})
    with pytest.raises(gittask.TaskError, match="not on the local main"):
        gittask.op_publish({**spec, "commit": side})


def test_publish_pushes_a_release_branch_never_the_default_branch(tmp_path, monkeypatch):
    """Self-publish opens a pull request: the deployed commit goes to agentopolis/release-<id>."""
    import subprocess as sp

    from city.projects import gittask

    root = tmp_path / "projects"
    repo = root / "city-self" / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    head = commit(repo, "a")
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(root))
    monkeypatch.setattr(gittask, "TMP", tmp_path)
    monkeypatch.setattr(gittask, "load_credential", lambda: None)
    pushed = []
    real_run = sp.run

    def fake_run(cmd, *args, **kwargs):
        if "push" in cmd:
            pushed.append(cmd)
            return sp.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)
    monkeypatch.setattr(gittask.subprocess, "run", fake_run)
    out = gittask.op_publish({"project_dir": str(root / "city-self"), "url": "https://github.com/owner/repo.git",
                              "allowed_hosts": ["github.com"], "default_branch": "main", "commit": head})
    assert pushed and pushed[0][-1] == f"{head}:refs/heads/agentopolis/release-{head[:10]}"
    assert not any(part.endswith(":refs/heads/main") for part in pushed[0])
    assert out["branch"] == f"agentopolis/release-{head[:10]}"
    assert out["create_link"].endswith(f"main...agentopolis/release-{head[:10]}?expand=1")


def test_open_pull_request_still_refuses_the_default_branch(tmp_path, monkeypatch):
    from city.projects import gittask

    root = tmp_path / "projects"
    (root / "p" / "repo").mkdir(parents=True)
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(root))
    with pytest.raises(gittask.TaskError, match="never pushes the default branch"):
        gittask.op_push({"project_dir": str(root / "p"), "url": "https://github.com/o/r.git",
                         "allowed_hosts": ["github.com"], "source": "main", "branch": "agentopolis/main",
                         "default_branch": "agentopolis/main", "title": "t"})


def test_publish_setting_is_validated():
    from city.config import ConfigError, Settings

    assert Settings(city_self_project="agentopolis-main", city_publish_after_hours=24).city_publish_after_hours == 24
    with pytest.raises(ConfigError):
        Settings(city_publish_after_hours=0)
    with pytest.raises(ConfigError):
        Settings(city_self_project="../etc")


def test_git_failure_is_not_reported_as_uncommitted(repos, monkeypatch):
    project, app, _ = repos

    async def failing(cmd, *, cwd=None, timeout=600, **_):
        return 128, "fatal: detected dubious ownership in repository"

    monkeypatch.setattr(selfdeploy, "run", failing)
    r = ff(project, app)
    assert not r.applied and "git cannot read" in r.notice and "uncommitted" not in r.notice
    assert selfdeploy.GIT[:3] == ["git", "-c", "safe.directory=*"]

