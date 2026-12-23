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


def commit(cwd, name, text, msg=None):
    (cwd / name).write_text(text)
    sh("add", name, cwd=cwd)
    sh("commit", "-q", "-m", msg or f"add {name}", cwd=cwd)
    return sh("rev-parse", "HEAD", cwd=cwd).strip()


@pytest.fixture
def cloned(root, tmp_path):
    """A project cloned from an upstream repository (fetching is off: no network in tests)."""
    up = tmp_path / "upstream"
    up.mkdir()
    sh("init", "-q", "-b", "main", cwd=up)
    first = commit(up, "README.md", "hello\n")
    pdir = root / "site"
    pdir.mkdir()
    sh("clone", "-q", str(up), str(pdir / "repo"), cwd=root)
    return up, pdir, first


def prep(pdir, job_id, deps=()):
    return run({"op": "prepare", "project_dir": str(pdir), "job_id": job_id, "branch": f"job/{job_id}-x",
                "default_branch": "main", "fetch": False, "dependencies": list(deps)})


def test_a_new_job_starts_from_the_planners_merges(cloned):
    up, pdir, first = cloned
    assert prep(pdir, 1)["base_commit"] == first
    merged = commit(pdir / "repo", "hello.sh", "echo hi\n", "merge job 1")      # the planner merges, never pushes
    assert prep(pdir, 2)["base_commit"] == merged
    assert (pdir / "work" / "2" / "hello.sh").exists()


def test_a_new_job_follows_the_remote_when_nothing_is_local(cloned):
    up, pdir, first = cloned
    ahead = commit(up, "NEWS.md", "news\n")
    sh("fetch", "-q", "origin", cwd=pdir / "repo")                               # what prepare's fetch does
    assert prep(pdir, 1)["base_commit"] == ahead                                 # local main is behind: remote
    mine = commit(pdir / "repo", "mine.txt", "x\n")                              # now both moved: local wins
    assert prep(pdir, 2)["base_commit"] == mine


def test_dependencies_are_merged_into_the_new_workspace(cloned):
    up, pdir, first = cloned
    repo = pdir / "repo"
    sh("checkout", "-q", "-b", "job/3-a", cwd=repo)                             # as collect brings a job back
    commit(repo, "a.txt", "from job 3\n")
    sh("checkout", "-q", "-b", "job/4-b", "main", cwd=repo)
    commit(repo, "b.txt", "from job 4\n")
    sh("checkout", "-q", "main", cwd=repo)
    sh("merge", "-q", "--no-ff", "--no-edit", "job/4-b", cwd=repo)              # job 4 is merged, job 3 not yet
    res = prep(pdir, 5, ["job/3-a", "job/4-b", "job/9-gone"])
    work = pdir / "work" / "5"
    assert res["dependencies_merged"] == ["job/3-a"]                             # 4 is in the base; 9 has no branch
    assert (work / "a.txt").exists() and (work / "b.txt").exists()
    assert res["base_commit"] == sh("rev-parse", "HEAD", cwd=work).strip()      # the job's own diff starts after it
    assert sh("rev-parse", "--abbrev-ref", "HEAD", cwd=work).strip() == "job/5-x"
    assert sh("remote", cwd=work).strip() == ""


def test_a_conflicting_dependency_fails_cleanly(cloned):
    up, pdir, first = cloned
    repo = pdir / "repo"
    sh("checkout", "-q", "-b", "job/3-a", cwd=repo)
    commit(repo, "README.md", "from job 3\n")
    sh("checkout", "-q", "main", cwd=repo)
    commit(repo, "README.md", "from the planner\n")
    with pytest.raises(TaskError, match="job/3-a, a job this one depends on, conflicts"):
        prep(pdir, 4, ["job/3-a"])
    assert not (pdir / "work" / "4").exists()                                    # a retry starts fresh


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


# ---------- credential check (job 310) ----------

def _remote_and_project(root, tmp_path):
    pdir = str(root / "sandbox")
    run({"op": "init", "project_dir": pdir})
    remote = tmp_path / "remote.git"
    sh("init", "--bare", str(remote), cwd=tmp_path)
    return pdir, remote


def test_pushcheck_dry_run_writes_nothing(root, tmp_path, monkeypatch):
    import json
    pdir, remote = _remote_and_project(root, tmp_path)
    cred = tmp_path / "cred.json"
    cred.write_text(json.dumps({"kind": "token", "host": "example.com", "username": "u", "token": "tok-SECRET-123"}))
    monkeypatch.setenv("CITY_GIT_CREDENTIAL", str(cred))
    monkeypatch.setattr(gittask, "TMP", tmp_path)
    monkeypatch.setattr(gittask, "load_credential", lambda: {"kind": "token", "token": "tok-SECRET-123"})
    monkeypatch.setattr(gittask, "parse_git_url",
                        lambda u, h: type("U", (), {"url": f"file://{remote}", "host": "example.com", "path": "r"})())
    monkeypatch.setattr(gittask, "git_env", lambda network: {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"})
    res = run({"op": "pushcheck", "project_dir": pdir, "url": "x", "default_branch": "main"})
    assert res["verdict"] == "ok"
    assert sh("branch", "-a", cwd=remote).strip() == ""          # nothing reached the remote


def test_pushcheck_refusal_and_network_error_are_told_apart(root, tmp_path, monkeypatch):
    pdir, _ = _remote_and_project(root, tmp_path)
    monkeypatch.setenv("CITY_GIT_CREDENTIAL", str(tmp_path / "unused"))
    monkeypatch.setattr(gittask, "TMP", tmp_path)
    monkeypatch.setattr(gittask, "load_credential",
                        lambda: {"kind": "ssh", "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAkeybody\n"
                                 "-----END OPENSSH PRIVATE KEY-----"})
    monkeypatch.setattr(gittask, "parse_git_url",
                        lambda u, h: type("U", (), {"url": "ssh://git@example.com/r.git", "host": "example.com",
                                                    "path": "r"})())

    def fake(stderr):
        def _run(cmd, **kw):
            if "push" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", stderr)
            return real(cmd, **kw)
        return _run

    real = subprocess.run
    spec = {"op": "pushcheck", "project_dir": pdir, "url": "x", "default_branch": "main"}
    monkeypatch.setattr(gittask.subprocess, "run", fake("ERROR: The key you've used is read-only\nfatal: Could not "
                                                        "read from remote repository. AAAAkeybody"))
    res = run(spec)
    assert res["verdict"] == "refused" and "read-only" in res["message"]
    assert "AAAAkeybody" not in res["message"]
    monkeypatch.setattr(gittask.subprocess, "run", fake("ssh: Could not resolve hostname example.com\nfatal: Could "
                                                        "not read from remote repository."))
    assert run(spec)["verdict"] == "unreachable"
    monkeypatch.setattr(gittask.subprocess, "run", fake("fatal: unable to access: The requested URL returned error: 403"
                                                        " token tok-SECRET-123"))
    monkeypatch.setattr(gittask, "load_credential", lambda: {"kind": "token", "token": "tok-SECRET-123"})
    res = run(spec)
    assert res["verdict"] == "refused" and "tok-SECRET-123" not in res["message"]


def test_scrub_removes_secrets_and_url_passwords():
    out = gittask.scrub("https://u:hunter2pass@example.com/r failed with tok-SECRET-123", ["tok-SECRET-123"])
    assert "hunter2pass" not in out and "tok-SECRET-123" not in out


def test_a_closed_jobs_commits_are_saved_before_its_workspace_goes(cloned):
    up, pdir, first = cloned
    prep(pdir, 6)
    work, repo = pdir / "work" / "6", pdir / "repo"
    head = commit(work, "late.txt", "written after the last collect\n")
    res = run({"op": "release", "project_dir": str(pdir), "jobs": [{"id": 6, "branch": "job/6-x"}, {"id": 99, "branch": None}]})
    assert res == {"removed": [6], "kept": {}} and not work.exists()
    assert sh("rev-parse", "job/6-x", cwd=repo).strip() == head

    # Tried again after its workspace is gone: it goes on from its own commits, same base.
    again = run({"op": "prepare", "project_dir": str(pdir), "job_id": 6, "branch": "job/6-x", "default_branch": "main",
                 "fetch": False, "base_commit": first, "dependencies": []})
    assert again["created"] and again["resumed"] and again["base_commit"] == first
    assert (work / "late.txt").exists() and sh("rev-parse", "HEAD", cwd=work).strip() == head


def test_a_workspace_whose_commits_cannot_be_saved_stays(cloned):
    up, pdir, first = cloned
    prep(pdir, 6)
    work, repo = pdir / "work" / "6", pdir / "repo"
    commit(work, "a.txt", "the worker's\n")
    sh("checkout", "-q", "-b", "job/6-x", cwd=repo)
    mine = commit(repo, "b.txt", "the planner's own commit on that branch\n")
    sh("checkout", "-q", "main", cwd=repo)
    res = run({"op": "release", "project_dir": str(pdir), "jobs": [{"id": 6, "branch": "job/6-x"}]})
    assert res["removed"] == [] and "6" in res["kept"] and work.exists()
    assert sh("rev-parse", "job/6-x", cwd=repo).strip() == mine


def test_a_remote_that_does_not_answer_does_not_fail_the_job(cloned, monkeypatch):
    up, pdir, first = cloned
    sh("remote", "set-url", "origin", str(pdir / "gone"), cwd=pdir / "repo")
    res = run({"op": "prepare", "project_dir": str(pdir), "job_id": 8, "branch": "job/8-x", "default_branch": "main"})
    assert res["created"] and res["base_commit"] == first and res["fetch_error"]
