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


def test_remove_job_files_and_only_merged_matching_branches(tmp_path):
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
    removed = remove_job_files(root, job(12, branch="job/12-merged", default_branch="main"))
    assert not (root / "demo" / "logs" / "12").exists()
    assert not (root / "demo" / "work" / "12").exists()
    branches = git(repo, "branch", "--list").stdout
    assert "job/12-merged" not in branches
    assert "job/12-unmerged" in branches
    assert "job/120-other" in branches
    assert any("job/12-merged" in item for item in removed)


def test_remove_job_files_continues_when_git_fails(tmp_path):
    root = tmp_path / "projects"
    repo = root / "demo" / "repo"
    (repo / ".git").mkdir(parents=True)
    for folder in (root / "demo" / "logs" / "13", root / "demo" / "work" / "13"):
        folder.mkdir(parents=True)
        (folder / "data").write_text("x")

    removed = remove_job_files(root, job(13, default_branch="main"))

    assert not (root / "demo" / "logs" / "13").exists()
    assert not (root / "demo" / "work" / "13").exists()
    assert len(removed) == 2


def test_workspaces_of_closed_jobs_go_and_the_others_stay(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from city.dispatcher.service import Dispatcher

    for name in ("1", "2", "3", "notes"):
        (tmp_path / "demo" / "work" / name).mkdir(parents=True)
    (tmp_path / "demo" / "logs" / "1").mkdir(parents=True)

    class Records:
        async def jobs_closed(self, ids):
            assert sorted(ids) == [1, 2]
            return [1]                                       # 2 is in review

    d = SimpleNamespace(settings=SimpleNamespace(projects_dir=str(tmp_path)), records=Records(),
                        jobs={3: None}, _workspaces_pruned=float("-inf"), _workspaces_kept=set())
    asyncio.run(Dispatcher.prune_workspaces(d))              # 3 is running, whatever its status says
    assert sorted(p.name for p in (tmp_path / "demo" / "work").iterdir()) == ["2", "3", "notes"]
    assert (tmp_path / "demo" / "logs" / "1").is_dir()
