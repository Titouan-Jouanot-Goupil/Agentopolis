import asyncio
from datetime import UTC, datetime, timedelta
import subprocess

import pytest

from city.security.selfupdate import apply


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


def commit(path, message, value):
    (path / "file.txt").write_text(value)
    git(path, "add", "file.txt")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", message)


@pytest.fixture
def repos(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-b", "main")
    commit(seed, "base", "base\n")
    base = git(seed, "rev-parse", "HEAD")
    commit(seed, "release", "release\n")
    git(seed, "tag", "v1.2.0")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "--bare", str(seed), str(bare)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    git(work, "checkout", "--detach", base)
    git(work, "config", "user.name", "Test")
    git(work, "config", "user.email", "test@example.com")
    return work, bare


def release():
    return {"version": "1.2.0", "tag": "v1.2.0", "cooldown_ends": datetime.now(UTC) - timedelta(seconds=1)}


def test_fast_forwards_to_cooled_down_release(repos):
    work, bare = repos
    before = git(work, "rev-parse", "HEAD")
    result = asyncio.run(apply("owner/repo", release(), mode="auto", workdir=work, remote_url=str(bare)))
    assert result.applied
    assert not result.notice
    assert git(work, "rev-parse", "HEAD") != before
    assert git(work, "describe", "--tags", "--exact-match") == "v1.2.0"
    assert any("fetching public tag" in line for line in result.lines)


def test_local_commit_stops_with_notice(repos):
    work, bare = repos
    commit(work, "local", "local\n")
    before = git(work, "rev-parse", "HEAD")
    result = asyncio.run(apply("owner/repo", release(), mode="auto", workdir=work, remote_url=str(bare)))
    assert not result.applied
    assert result.notice == "local commits not in release 1.2.0: update by hand"
    assert git(work, "rev-parse", "HEAD") == before


def test_dirty_worktree_stops_before_fetch_or_change(repos):
    work, bare = repos
    (work / "file.txt").write_text("uncommitted\n")
    before = git(work, "rev-parse", "HEAD")
    result = asyncio.run(apply("owner/repo", release(), mode="auto", workdir=work, remote_url=str(bare)))
    assert not result.applied
    assert "dirty" in result.notice
    assert git(work, "rev-parse", "HEAD") == before
    assert (work / "file.txt").read_text() == "uncommitted\n"


def test_notify_mode_does_not_touch_repo(repos):
    work, bare = repos
    before = git(work, "rev-parse", "HEAD")
    result = asyncio.run(apply("owner/repo", release(), mode="notify", workdir=work, remote_url=str(bare)))
    assert not result.applied
    assert not result.notice
    assert git(work, "rev-parse", "HEAD") == before
    assert not any("fetch" in line for line in result.lines)


def test_cooldown_not_over_does_not_touch_repo(repos):
    work, bare = repos
    pending = {**release(), "cooldown_ends": datetime.now(UTC) + timedelta(days=1)}
    before = git(work, "rev-parse", "HEAD")
    result = asyncio.run(apply("owner/repo", pending, mode="auto", workdir=work, remote_url=str(bare)))
    assert not result.applied
    assert not result.notice
    assert git(work, "rev-parse", "HEAD") == before
    assert not any("fetch" in line for line in result.lines)
