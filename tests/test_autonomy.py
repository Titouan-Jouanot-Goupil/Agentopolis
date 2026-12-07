"""0.9.6: shared dependencies, pushes and pull requests, automatic reviews (no database)."""

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from city.adapters import aider
from city.adapters.common import build_prompt
from city.dispatcher import deps
from city.dispatcher.docker import Mount, RunSpec
from city.mcp import server
from city.planner import review
from city.projects import gittask
from city.projects.gittask import TaskError
from city.projects.urls import GitUrl

from .test_gittask import root, sh  # noqa: F401  (fixture)

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0


# ---------- shared dependencies ----------

def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_manifests_of_a_single_package(tmp_path):
    assert deps.manifests(tmp_path) is None                               # no package.json
    write(tmp_path / "package.json", '{"name": "site", "scripts": {"build": "next build"}}')
    write(tmp_path / "package-lock.json", "{}")
    write(tmp_path / "src" / "page.tsx", "x")
    files = deps.manifests(tmp_path)
    assert sorted(files) == ["package-lock.json", "package.json"]
    write(tmp_path / "package.json", '{"workspaces": ["a"]}')               # a monorepo: not served
    assert deps.manifests(tmp_path) is None
    write(tmp_path / "package.json", "not json")
    assert deps.manifests(tmp_path) is None
    write(tmp_path / "package.json", "{}")
    (tmp_path / ".yarn").mkdir()                                            # Yarn Plug'n'Play: not served
    assert deps.manifests(tmp_path) is None


def test_the_cache_key_follows_the_lockfile_the_command_and_the_image():
    files = {"package.json": b"{}", "package-lock.json": b"{1}"}
    key = deps.cache_key("npm ci", "sha256:a", files)
    assert key == deps.cache_key(" npm ci ", "sha256:a", dict(reversed(files.items())))
    assert key != deps.cache_key("npm ci", "sha256:a", {**files, "package-lock.json": b"{2}"})
    assert key != deps.cache_key("npm install", "sha256:a", files)
    assert key != deps.cache_key("npm ci", "sha256:b", files)


def test_the_shared_install_is_mounted_read_only_with_writable_caches(tmp_path):
    mounts, extra = deps.mounts_for(tmp_path / "k" / "node_modules", "/work")
    assert mounts == [Mount(str(tmp_path / "k" / "node_modules"), "/work/node_modules", read_only=True)]
    assert set(extra) == {f"/work/node_modules/{w}" for w in deps.WRITABLE}
    spec = RunSpec(image="i", mounts=mounts, tmpfs_extra=extra).to_api()
    assert spec["HostConfig"]["Binds"][0].endswith(":/work/node_modules:ro")
    assert set(spec["HostConfig"]["Tmpfs"]) == {"/tmp", *extra}
    assert all("nosuid" in v for v in spec["HostConfig"]["Tmpfs"].values())
    script = deps.install_script("npm ci")
    assert script.startswith("( npm ci ) && test -d node_modules") and "node_modules/.cache" in script


def test_old_installs_are_pruned_but_never_one_in_use(tmp_path):
    root_ = tmp_path / "site"
    for i, name in enumerate(["a", "b", "c", "d"]):
        (root_ / name / "node_modules").mkdir(parents=True)
        (root_ / name / ".used").touch()
        os.utime(root_ / name / ".used", (1000 + i, 1000 + i))
    (root_ / "e.partial").mkdir()
    (root_ / "broken").mkdir()
    removed = deps.prune_project(root_, 2, in_use={"a"})
    assert sorted(removed) == ["b", "broken", "e.partial"]
    assert sorted(p.name for p in root_.iterdir()) == ["a", "c", "d"]
    (tmp_path / "gone" / "x").mkdir(parents=True)
    assert deps.prune_gone(tmp_path, {"site"}) == ["gone"]


def test_hold_and_release_count_mounts():
    class D:
        deps_in_use: dict = {}
        deps_locks: dict = {}
    d = D()
    key = deps.hold(d, Path("/c/deps/site/abc/node_modules"))
    deps.hold(d, Path("/c/deps/site/abc/node_modules"))
    assert key == "site/abc" and deps.busy_keys(d, "site") == {"abc"} and deps.busy_keys(d, "other") == set()
    deps.release(d, key)
    deps.release(d, key)
    deps.release(d, key)
    assert d.deps_in_use == {}


# ---------- prompts: the build ----------

JOB = {"id": 7, "title": "Restyle", "goal": "Restyle the header.", "context": "", "done_criteria": "It builds."}


def test_workers_get_the_build_command_when_the_city_mounted_the_dependencies(monkeypatch):
    monkeypatch.setattr(aider, "mentioned_files", lambda text: [])
    monkeypatch.setattr(aider, "new_files_named", lambda text: [])
    plain = build_prompt(dict(JOB))
    assert "## Build" not in plain
    text = build_prompt({**JOB, "build": {"node_modules": True, "build_cmd": "npm run build"}})
    assert "## Build" in text and "`npm run build`" in text and "Never run npm install" in text
    assert aider.command({**JOB, "build": {"node_modules": True, "build_cmd": "npm run build"}}, "m", "/tmp/p")[-3:] \
        == ["--test-cmd", "npm run build", "--auto-test"]
    assert "--test-cmd" not in aider.command({**JOB, "build": {"node_modules": False, "build_cmd": ""}}, "m", "/tmp/p")


# ---------- pushes ----------

def test_push_branch_names_options_and_links():
    assert gittask.push_branch_name("restyle") == "agentopolis/restyle"
    assert gittask.push_branch_name("agentopolis/restyle/") == "agentopolis/restyle"
    with pytest.raises(TaskError):
        gittask.push_branch_name("a..b")
    assert gittask.push_options("github.com", "main", "T", "b") == []
    opts = gittask.push_options("gitlab.com", "main", "Restyle", "line 1\nline 2")
    assert "merge_request.create" in opts and "merge_request.target=main" in opts
    assert "merge_request.description=line 1<br>line 2" in opts and not any("\n" in o for o in opts)
    gl = ("remote: View merge request for agentopolis/x:\nremote:   https://gitlab.com/o/r/-/merge_requests/12\n")
    assert gittask.remote_links(gl) == {"pull_request": "https://gitlab.com/o/r/-/merge_requests/12"}
    gl_new = "remote:   https://gitlab.com/o/r/-/merge_requests/new?merge_request%5Bsource_branch%5D=x\n"
    assert gittask.remote_links(gl_new)["create_link"].startswith("https://gitlab.com/o/r/-/merge_requests/new?")
    gh = "remote:      https://github.com/o/r/pull/new/agentopolis/x\n"
    assert gittask.remote_links(gh) == {"create_link": "https://github.com/o/r/pull/new/agentopolis/x"}


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_push_from_a_clean_copy_never_the_default_branch_never_forced(root, tmp_path, monkeypatch):  # noqa: F811
    pdir = root / "site"
    gittask.run({"op": "init", "project_dir": str(pdir), "branch": "main"})
    repo = pdir / "repo"
    write(repo / "README.md", "hello\n")
    sh("add", "README.md", cwd=repo)
    sh("commit", "-qm", "readme", cwd=repo)
    # The planner can write repo's config: a command there must never run with the credential.
    marker = tmp_path / "should-not-run"
    sh("config", "core.sshCommand", f"touch {marker}", cwd=repo)
    sh("config", "core.fsmonitor", f"touch {marker}", cwd=repo)
    remote = tmp_path / "remote.git"
    sh("init", "-q", "--bare", str(remote), cwd=tmp_path)
    monkeypatch.setattr(gittask, "parse_git_url",
                        lambda url, hosts: GitUrl(f"file://{remote}", "https", "example.com", "o/r.git"))
    real_env = gittask.git_env
    monkeypatch.setattr(gittask, "git_env", lambda network: {**real_env(network), "GIT_ALLOW_PROTOCOL": "file"})
    spec = {"op": "push", "project_dir": str(pdir), "url": "x", "source": "main", "branch": "restyle",
            "default_branch": "main", "title": "Restyle the site", "description": "Why\nand how"}
    out = gittask.run(spec)
    assert out["pushed"] and out["branch"] == "agentopolis/restyle" and "pull_request" not in out
    assert "no merge request" in out["note"]
    assert sh("rev-parse", "agentopolis/restyle", cwd=remote).strip() == out["head"]
    assert not marker.exists()
    assert not (gittask.TMP / "city-push.git").exists()
    sh("config", "--unset", "core.fsmonitor", cwd=repo)            # the test's own commits below

    with pytest.raises(TaskError, match="never pushes the default branch"):
        gittask.run({**spec, "branch": "agentopolis/main", "default_branch": "agentopolis/main"})
    with pytest.raises(TaskError, match="moved"):
        gittask.run({**spec, "expect_head": "0" * 40})
    # The remote branch moved on: a push that would lose its commits is refused, never forced.
    other = tmp_path / "other"
    sh("clone", "-q", str(remote), str(other), cwd=tmp_path)
    sh("checkout", "-q", "agentopolis/restyle", cwd=other)
    write(other / "B.md", "b\n")
    sh("add", "B.md", cwd=other)
    sh("commit", "-qm", "b", cwd=other)
    sh("push", "-q", "origin", "agentopolis/restyle", cwd=other)
    write(repo / "C.md", "c\n")
    sh("add", "C.md", cwd=repo)
    sh("commit", "-qm", "c", cwd=repo)
    with pytest.raises(TaskError, match="never forced"):
        gittask.run(spec)


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_workspaces_exclude_node_modules_and_exports_take_a_push_folder(root):  # noqa: F811
    pdir = root / "site"
    gittask.run({"op": "init", "project_dir": str(pdir), "branch": "main"})
    write(pdir / "repo" / "index.html", "<p>hi</p>\n")
    sh("add", "index.html", cwd=pdir / "repo")
    sh("commit", "-qm", "page", cwd=pdir / "repo")
    res = gittask.run({"op": "prepare", "project_dir": str(pdir), "job_id": 3, "branch": "job/3-x",
                       "default_branch": "main"})
    work = Path(res["workdir"])
    exclude = (work / ".git" / "info" / "exclude").read_text()
    assert exclude.count("/node_modules/") == 1
    gittask.exclude_node_modules(work)
    assert (work / ".git" / "info" / "exclude").read_text().count("/node_modules/") == 1
    (work / "node_modules").mkdir()
    write(work / "node_modules" / "x.js", "x")
    assert sh("status", "--porcelain", cwd=work) == ""
    out = gittask.run({"op": "export", "project_dir": str(pdir), "folder": "push-12", "branch": "main"})
    assert out["dir"].endswith("/preview/push-12/src")
    with pytest.raises(TaskError, match="invalid export folder"):
        gittask.run({"op": "export", "project_dir": str(pdir), "folder": "../x", "branch": "main"})


def test_github_pull_requests_use_the_api_with_a_token(monkeypatch):
    calls = []

    class Resp:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(self.data).encode()

    def urlopen(req, timeout=0):
        calls.append((req.get_method(), req.full_url, req.headers.get("Authorization"),
                      json.loads(req.data) if req.data else None))
        return Resp({"html_url": "https://github.com/o/r/pull/5"})

    monkeypatch.setattr(gittask.urllib.request, "urlopen", urlopen)
    url = gittask.github_pull_request("o/r.git", "tok", "agentopolis/x", "main", "T", "B")
    assert url == "https://github.com/o/r/pull/5"
    method, full, auth, body = calls[0]
    assert method == "POST" and full.endswith("/repos/o/r/pulls") and auth == "Bearer tok"
    assert body["head"] == "agentopolis/x" and body["base"] == "main"
    with pytest.raises(TaskError):
        gittask.github_pull_request("o/r/extra", "tok", "h", "main", "T", "B")


# ---------- the planner's MCP tool ----------

def test_open_pull_request_waits_for_the_push(monkeypatch):
    seen = []
    states = iter(["pending", "running", "done"])

    def fake_api(method, path, body=None, query=None):
        seen.append((method, path, body))
        if method == "POST":
            return {"task_id": 9}
        return {"id": 9, "status": next(states), "result": {"pull_request": "https://gitlab.com/o/r/-/merge_requests/1"}}

    monkeypatch.setattr(server, "api", fake_api)
    out = server.open_pull_request({"project": "site", "title": "T", "branch": "b"}, wait=60, sleep=lambda s: None)
    assert out["status"] == "done" and seen[0] == ("POST", "/projects/site/pull-requests", {"title": "T", "branch": "b"})
    states = iter(["running"] * 5)
    out = server.open_pull_request({"project": "site", "title": "T"}, wait=0, sleep=lambda s: None)
    assert "still running" in out["note"]
    with pytest.raises(server.ToolError):
        server.open_pull_request({"project": "Bad Name", "title": "T"}, wait=0)


# ---------- automatic reviews (the planner side) ----------

NOW = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)          # a Monday


@pytest.mark.parametrize("text,expected", [
    ("You've hit your session limit · resets 3:45pm", datetime(2026, 12, 7, 15, 47, tzinfo=UTC)),
    ("You've hit your session limit · resets 9am", datetime(2026, 12, 8, 9, 2, tzinfo=UTC)),
    ("You've hit your weekly limit · resets Mon 12:00am", datetime(2026, 12, 14, 0, 2, tzinfo=UTC)),
    ("You've hit your weekly limit · resets Wed 3pm", datetime(2026, 12, 9, 15, 2, tzinfo=UTC)),
    ("You've hit your limit", datetime(2026, 12, 7, 15, 0, tzinfo=UTC)),
])
def test_the_reset_time_of_a_limit_message(text, expected):
    assert review.reset_time(text, NOW) == expected


def test_the_outcome_of_a_run():
    done = review.classify({"type": "result", "subtype": "success", "is_error": False, "result": "Accepted 50.",
                            "num_turns": 12}, [], 0, NOW)
    assert done == {"status": "done", "turns": 12, "summary": "Accepted 50."}
    limit = review.classify({"type": "result", "subtype": "success", "is_error": True,
                             "result": "You've hit your session limit · resets 3:45pm"}, [], 0, NOW)
    assert limit["status"] == "limit" and limit["resets_at"].startswith("2026-12-07T15:47")
    login = review.classify({"type": "result", "subtype": "success", "is_error": True,
                             "result": "Invalid API key · Please run /login"}, [], 1, NOW)
    assert login["status"] == "failed" and "Sign in again" in login["error"]
    none = review.classify(None, ["boom"], 1, NOW)
    assert none["status"] == "failed" and "exit code 1" in none["error"] and "boom" in none["error"]
    # A limit only counts on a failed run: a summary that mentions one is fine.
    ok = review.classify({"type": "result", "subtype": "success", "is_error": False,
                          "result": "Noted: the build hit your limit of 2 MB"}, [], 0, NOW)
    assert ok["status"] == "done"


def test_busy_while_the_admin_types_or_a_review_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(review, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(review, "session_activity", lambda: int(time.time()) - 120)
    assert review.busy_reason(10) and review.idle(["10"]) == 1
    assert review.busy_reason(1) is None and review.idle(["1"]) == 0
    monkeypatch.setattr(review, "session_activity", lambda: None)              # no session at all
    assert review.busy_reason(10) is None
    import fcntl
    fd = os.open(tmp_path / "lock", os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert review.busy_reason(0) == "a review is already running"
        monkeypatch.setattr(review, "paid_problems", lambda: [])
        assert review.review(["--id", "1", "--jobs", "5"]) == 0
        assert json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])["status"] == "busy"
    finally:
        os.close(fd)


def test_exec_modes_write_with_the_citys_umask(monkeypatch, capsys):
    from city.planner import __main__ as planner_main
    monkeypatch.setattr(review, "busy_reason", lambda minutes: None)
    old = os.umask(0)
    try:
        assert planner_main.main(["idle", "5"]) == 0
        assert os.umask(0) == 0o007
    finally:
        os.umask(old)


def test_a_review_run_streams_claude_and_reports(tmp_path, monkeypatch, capsys):
    # A fake Claude Code, run by the interpreter (/tmp may be noexec in a container).
    fake = write(tmp_path / "fake_claude.py", "import json, sys\n"
                 "assert sys.argv[1:3] == ['-p', 'prompt'] and '--no-session-persistence' in sys.argv\n"
                 "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'ok'}]}}))\n"
                 "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False,"
                 " 'result': 'Accepted 5.', 'num_turns': 3}))\n")
    real = review.claude_command
    monkeypatch.setattr(review, "claude_command", lambda prompt: [sys.executable, str(fake), *real("prompt")[1:]])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(review, "PROJECTS", tmp_path)
    monkeypatch.setattr(review, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(review, "session_activity", lambda: None)
    monkeypatch.setattr(review, "paid_problems", lambda: [])
    assert review.review(["--id", "4", "--jobs", "5,6", "--new", "6", "--minutes", "5"]) == 0
    out = json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])
    assert out["status"] == "done" and out["summary"] == "Accepted 5." and out["turns"] == 3
    transcript = tmp_path / "home" / "reviews" / "4.jsonl"
    assert transcript.is_file() and '"Accepted 5."' in transcript.read_text()
    cmd = real("p")
    assert "--no-session-persistence" in cmd and cmd[:2] == ["claude", "-p"]
    monkeypatch.setattr(review, "paid_problems", lambda: ["ANTHROPIC_API_KEY is set"])
    assert review.review(["--id", "5", "--jobs", "5"]) == 0
    assert json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])["status"] == "failed"
