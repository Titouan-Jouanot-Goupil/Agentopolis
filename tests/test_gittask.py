"""The git operations, with real git, on local repositories in a temp folder."""

import os
import subprocess

import pytest

from city.projects import gittask
from city.projects.gittask import TaskError, run

pytestmark = pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                                reason="no git")


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "projects"
    r.mkdir()
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(r))
    return r


def sh(*args, cwd):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def test_init_prepare_collect(root):
    pdir = str(root / "sandbox")
    res = run({"op": "init", "project_dir": pdir})
    assert res["default_branch"] == "main" and len(res["head"]) == 40
    assert sh("config", "core.hooksPath", cwd=root / "sandbox" / "repo").strip() == "/dev/null"
    with pytest.raises(TaskError, match="already has"):
        run({"op": "init", "project_dir": pdir})

    prep = run({"op": "prepare", "project_dir": pdir, "job_id": 7, "branch": "job/7-hello", "default_branch": "main"})
    work = root / "sandbox" / "work" / "7"
    assert prep["created"] and prep["base_commit"] == res["head"] and prep["fetched"] is False
    assert sh("rev-parse", "--abbrev-ref", "HEAD", cwd=work).strip() == "job/7-hello"
    assert sh("remote", cwd=work).strip() == ""           # the job never sees the main repo's path
    assert (root / "sandbox" / "logs" / "7").is_dir()
    # not hardlinked: the job cannot alter the main repository's objects
    objs = [p for p in (work / ".git" / "objects").rglob("*") if p.is_file()]
    assert objs and all(p.stat().st_nlink == 1 for p in objs)

    (work / "HELLO.md").write_text("hello\nworld\n")
    sh("add", "HELLO.md", cwd=work)
    sh("commit", "-q", "-m", "hello", cwd=work)
    # A planted hook and config in the untrusted workspace must not run on collect.
    (work / ".git" / "hooks" / "pre-upload").write_text("#!/bin/sh\ntouch /tmp/pwned\n")
    sh("config", "core.fsmonitor", "touch " + str(root / "pwned"), cwd=work)

    again = run({"op": "prepare", "project_dir": pdir, "job_id": 7, "branch": "job/7-hello", "default_branch": "main"})
    assert again["created"] is False                     # a second attempt keeps the workspace

    got = run({"op": "collect", "project_dir": pdir, "job_id": 7, "branch": "job/7-hello",
               "base_commit": prep["base_commit"]})
    assert got["branch_found"] and got["commits"] == 1
    assert got["files"] == [{"path": "HELLO.md", "added": 2, "deleted": 0}]
    assert (got["insertions"], got["deletions"]) == (2, 0)
    assert not (root / "pwned").exists()
    assert "job/7-hello" in sh("branch", "--list", cwd=root / "sandbox" / "repo")


def test_clone_from_allowed_url_only(root):
    with pytest.raises(TaskError, match="host not allowed"):
        run({"op": "clone", "project_dir": str(root / "x"), "url": "https://evil.example.com/a/b.git",
             "allowed_hosts": ["github.com"]})
    with pytest.raises(TaskError):
        run({"op": "check", "url": "file:///etc", "allowed_hosts": ["github.com"]})


def test_project_dir_must_be_inside_the_root(root, tmp_path):
    for bad in [str(tmp_path / "elsewhere"), str(root / ".." / "x"), str(root / "a" / "b"), str(root / "Bad")]:
        with pytest.raises(TaskError, match="outside"):
            run({"op": "init", "project_dir": bad})


@pytest.mark.parametrize("branch", ["-x", "a..b", "/a", "a/", "a b", ""])
def test_bad_branch_names(root, branch):
    run({"op": "init", "project_dir": str(root / "p")})
    with pytest.raises(TaskError):
        run({"op": "prepare", "project_dir": str(root / "p"), "job_id": 1, "branch": branch})


def test_main_prints_result_line(root, monkeypatch, capsys):
    import json

    monkeypatch.setenv("CITY_TASK", json.dumps({"op": "init", "project_dir": str(root / "q")}))
    assert gittask.main() == 0
    assert capsys.readouterr().out.startswith("CITY-RESULT {")
    assert gittask.main() == 1
    assert "CITY-ERROR this project already has a repository" in capsys.readouterr().out
