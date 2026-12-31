import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from city.dispatcher.cleanup import append_archive, old_preview_ids, prune_archive, remove_job_files, select_jobs
from city.dispatcher.previews import remove_preview


NOW = datetime(2026, 12, 10, tzinfo=UTC)


def job(job_id, status="accepted", **extra):
    return {"id": job_id, "status": status, "updated_at": NOW - timedelta(days=40),
            "finished_at": NOW - timedelta(days=40), "depends_on": [], "parent_id": None,
            "project_name": "demo", "title": f"Job {job_id}", "branch": None, "base_commit": "abc",
            "report": {"outcome": "changes"}, **extra}


def test_select_old_finished_and_guard_dependencies_and_parent():
    rows = [job(1), job(2, "cancelled"), job(3, "failed", finished_at=None),
            job(4, "split"), job(5, "ready", depends_on=[1]), job(6, "waiting_input", parent_id=2),
            job(7, "claimed"), job(8, "in_review"), job(9, "retry"),
            job(10, "accepted", finished_at=NOW - timedelta(days=10)),
            job(11, "accepted", finished_at=NOW - timedelta(days=40))]
    assert {r["id"] for r in select_jobs(rows, 30, NOW)} == {3, 4, 11}
    assert select_jobs(rows, 0, NOW) == []


def test_old_previews_expire_after_review_window(tmp_path):
    rows = [job(1), job(2, "in_review"), job(3, "accepted", finished_at=NOW - timedelta(days=1))]
    assert old_preview_ids(rows, 2, NOW) == {1}
    assert old_preview_ids(rows, 0, NOW) == set()
    root = tmp_path / "previews"
    for suffix in ("", ".new", ".old"):
        path = root / f"1{suffix}"
        path.mkdir(parents=True)
        (path / "index.html").write_text("preview")
    remove_preview(root, 1)
    assert not list(root.iterdir())


def test_archive_append_and_prune(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()
    append_archive(root, job(1), NOW - timedelta(days=100))
    append_archive(root, job(2), NOW)
    path = root / ".archive" / "jobs.jsonl"
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0]["project"] == "demo" and lines[0]["outcome"] == "changes"
    assert lines[0]["deleted_at"] == (NOW - timedelta(days=100)).isoformat()
    assert prune_archive(root, 90, NOW) == 1
    assert [json.loads(line)["id"] for line in path.read_text().splitlines()] == [2]


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def test_remove_job_files_and_only_merged_matching_branches(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    repo = root / "demo" / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "user.name", "Test")
    (repo / "file").write_text("base\n")
    git(repo, "add", "file")
    git(repo, "commit", "-m", "base")
    git(repo, "checkout", "-b", "job/12-unmerged")
    (repo / "other").write_text("unmerged\n")
    git(repo, "add", "other")
    git(repo, "commit", "-m", "unmerged change")
    git(repo, "checkout", "main")
    git(repo, "checkout", "-b", "job/12-merged")
    (repo / "file").write_text("merged\n")
    git(repo, "commit", "-am", "merged change")
    git(repo, "checkout", "main")
    git(repo, "merge", "--no-ff", "job/12-merged", "-m", "merge")
    git(repo, "branch", "job/120-other")
    for folder in (root / "demo" / "logs" / "12", root / "demo" / "work" / "12"):
        folder.mkdir(parents=True)
        (folder / "data").write_text("x")
    from city.projects import gittask
    removed = remove_job_files(root, job(12))
    assert len(removed) == 2 and not any(Path(p).exists() for p in removed)
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(root))
    gone = gittask.op_forget({"project_dir": str(root / "demo"), "jobs": [12], "default_branch": "main"})
    assert gone == {"removed": ["job/12-merged"]}
    branches = git(repo, "branch", "--list").stdout
    assert "job/12-merged" not in branches
    assert "job/12-unmerged" in branches
    assert "job/120-other" in branches


def test_the_dispatcher_never_runs_git_itself():
    """It holds the Docker socket: git (with a repository's hooks and settings) runs in its own container."""
    import city.dispatcher
    for path in Path(city.dispatcher.__file__).parent.glob("*.py"):
        assert "subprocess" not in path.read_text(), path.name


def test_dependencies_of_a_job_that_can_be_tried_again_stay():
    recent = NOW - timedelta(days=2)
    rows = [job(1), job(2, depends_on=[1]), job(3, "failed", depends_on=[2], finished_at=recent), job(4)]
    assert {r["id"] for r in select_jobs(rows, 30, NOW)} == {4}          # 3 needs 2, which needs 1


def test_workspaces_of_closed_jobs_go_and_the_others_stay(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from city.dispatcher.service import Dispatcher

    for name in ("1", "2", "3", "notes"):
        (tmp_path / "demo" / "work" / name).mkdir(parents=True)
    (tmp_path / "demo" / "logs" / "1").mkdir(parents=True)

    class Records:
        async def jobs_closed(self, ids):
            return [{"id": i, "branch": f"job/{i}-x"} for i in ids if i in (1, 4)]            # 2 is in review

    calls = []

    async def git(op, spec, pdir, *, network):
        calls.append((op, [j["id"] for j in spec["jobs"]], pdir, network))
        return True, {"removed": [1], "kept": {"4": "its branch is not in the repository"}}, ""

    (tmp_path / "demo" / "work" / "4").mkdir()
    d = SimpleNamespace(settings=SimpleNamespace(projects_dir=str(tmp_path)), records=Records(), git=git,
                        jobs={3: None}, _workspaces_pruned=float("-inf"), _workspaces_kept=set())
    asyncio.run(Dispatcher.prune_workspaces(d))              # 3 is running, whatever its status says
    assert [(c[0], sorted(c[1]), c[2], c[3]) for c in calls] == [("release", [1, 4], tmp_path / "demo", False)]
    assert d._workspaces_kept == {4}
