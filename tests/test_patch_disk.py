"""Tests for disk-management features in patch runs and the watchdog.

Covers:
- Pre-build free-space check: cleanup first, refuse if still below.
- Build cache prune uses docker_build_cache_gb and the right buildx flag.
- Old :previous worker images are removed (service images kept).
- Watchdog disk_cleanup also prunes old :previous worker images.
- needs_you shows a Needs-you item when a run was refused for low disk.
- Settings validation for docker_build_cache_gb and patch_min_free_gb.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from city.config import ConfigError, Settings
from city.security import patch
from city.tester import health
from city.tester.run import TestRun
from city.web.needs import needs_you


# ---------------------------------------------------------------------------
# Helpers shared by multiple tests
# ---------------------------------------------------------------------------

class FakeSettings:
    docker_build_cache_gb = 4
    patch_min_free_gb = 10


class _Records:
    def __init__(self):
        self.state: dict = {}
        self.paused = None
        self.pauses: list = []
        self.runs: dict = {}
        self.open_vulns: dict = {}
        self.workers_list_result = []
        self.jobs = []
        self.reviews = []
        self.patch_runs_result = []

    async def patch_start(self, trigger):
        rid = len(self.runs) + 1
        self.runs[rid] = {"trigger": trigger, "result": None}
        return rid

    async def patch_update(self, rid, items, log, result=None):
        self.runs[rid].update(images=items, log=log)
        if result:
            self.runs[rid]["result"] = result

    async def vulns_open(self, component=None, severities=None, limit=500):
        return self.open_vulns.get(component, [])

    async def claims_pause(self, reason, by):
        self.paused = {"reason": reason, "by": by}
        self.pauses.append(reason)

    async def claims_resume(self):
        self.paused = None

    async def claims_paused(self):
        return self.paused

    async def jobs_claimed(self):
        return []

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_delete(self, key):
        self.state.pop(key, None)

    async def workers_list(self, include_removed=False):
        return self.workers_list_result

    async def job_list(self, status=None, limit=1000):
        return []

    async def patch_runs(self, limit=10):
        return self.patch_runs_result[:limit]


# ---------------------------------------------------------------------------
# Buildx flag detection
# ---------------------------------------------------------------------------

def test_buildx_prune_flag_uses_max_used_space_when_supported(monkeypatch):
    async def run_cmd(cmd, **kw):
        return 0, "  --max-used-space bytes  Keep data up to this amount\n  --keep-storage\n"

    monkeypatch.setattr(patch, "run", run_cmd)
    flag = asyncio.run(patch._buildx_prune_flag())
    assert flag == "--max-used-space"


def test_buildx_prune_flag_falls_back_to_keep_storage(monkeypatch):
    async def run_cmd(cmd, **kw):
        return 0, "  --keep-storage bytes  Keep data\n"

    monkeypatch.setattr(patch, "run", run_cmd)
    flag = asyncio.run(patch._buildx_prune_flag())
    assert flag == "--keep-storage"


def test_buildx_prune_flag_defaults_to_max_used_space_on_error(monkeypatch):
    async def run_cmd(cmd, **kw):
        raise OSError("docker not found")

    monkeypatch.setattr(patch, "run", run_cmd)
    flag = asyncio.run(patch._buildx_prune_flag())
    assert flag == "--max-used-space"


# ---------------------------------------------------------------------------
# Pre-build free-space check
# ---------------------------------------------------------------------------

class _FreeGbPatchRun(patch.PatchRun):
    """PatchRun subclass with controlled free-disk value."""

    def __init__(self, *args, free_gb=20.0, **kwargs):
        super().__init__(*args, **kwargs)
        self._free_gb_value = free_gb

    def _free_gb(self):
        return self._free_gb_value


def test_check_disk_before_build_passes_when_enough_space():
    pr = _FreeGbPatchRun(None, None, trigger="test", free_gb=20.0, settings=FakeSettings())
    asyncio.run(pr.check_disk_before_build())   # should not raise


def test_check_disk_before_build_cleans_up_then_passes(monkeypatch):
    cleanup_called = []

    async def cleanup(self):
        cleanup_called.append(True)
        self._free_gb_value = 15.0   # after cleanup there is enough space

    monkeypatch.setattr(_FreeGbPatchRun, "cleanup", cleanup)
    pr = _FreeGbPatchRun(None, None, trigger="test", free_gb=5.0, settings=FakeSettings())
    asyncio.run(pr.check_disk_before_build())
    assert len(cleanup_called) == 1


def test_check_disk_before_build_refuses_when_still_low_after_cleanup(monkeypatch):
    async def cleanup(self):
        pass   # cleanup does nothing; disk stays low

    monkeypatch.setattr(_FreeGbPatchRun, "cleanup", cleanup)
    records = _Records()
    pr = _FreeGbPatchRun(None, records, trigger="test", free_gb=3.0, settings=FakeSettings())
    with pytest.raises(patch.PatchError, match="not enough free disk space"):
        asyncio.run(pr.check_disk_before_build())
    # state entry must be recorded so the Needs-you box can show it
    assert records.state.get(patch.DISK_LOW_KEY) is not None
    assert records.state[patch.DISK_LOW_KEY]["free_gb"] == 3.0
    assert records.state[patch.DISK_LOW_KEY]["min_gb"] == 10


def test_check_disk_before_build_clears_state_on_success(monkeypatch):
    async def cleanup(self):
        pass

    monkeypatch.setattr(_FreeGbPatchRun, "cleanup", cleanup)
    records = _Records()
    records.state[patch.DISK_LOW_KEY] = {"free_gb": 3.0, "min_gb": 10}
    pr = _FreeGbPatchRun(None, records, trigger="test", free_gb=20.0, settings=FakeSettings())
    asyncio.run(pr.check_disk_before_build())
    assert patch.DISK_LOW_KEY not in records.state


# ---------------------------------------------------------------------------
# Old :previous worker image pruning (patch.py)
# ---------------------------------------------------------------------------

OLD = int(time.time()) - 8 * 86400   # 8 days ago (older than PREVIOUS_MAX_AGE_DAYS=7)
NEW = int(time.time()) - 1 * 86400   # 1 day ago


def _make_img(iid, tags, created=OLD):
    return {"Id": iid, "RepoTags": tags, "Created": created}


class _FakeDockerWithImages:
    def __init__(self, image_list, running=()):
        self._image_list = image_list
        self._running = list(running)
        self._removed = []
        self._by_tag = {}
        for img in image_list:
            for t in img.get("RepoTags") or []:
                self._by_tag[t] = img

    async def images(self):
        return self._image_list

    async def list(self, label, all_=False):
        result = []
        for r in self._running:
            img = self._by_tag.get(r)
            if img:
                result.append({"ImageID": img["Id"]})
            else:
                result.append({"ImageID": r})
        return result

    async def image_inspect(self, ref):
        img = self._by_tag.get(ref)
        if img:
            return {"Id": img["Id"]}
        return None

    async def image_remove(self, tag):
        self._by_tag.pop(tag, None)
        self._removed.append(tag)
        return True


def _make_patch_run(docker):
    pr = patch.PatchRun(docker, _Records(), trigger="test", settings=FakeSettings())
    return pr


def test_prune_old_worker_previous_removes_old_entries():
    worker_prev = _make_img("sha256:old1", ["city-worker-aider:previous"], created=OLD)
    worker_latest = _make_img("sha256:new1", ["city-worker-aider:latest"], created=NEW)
    docker = _FakeDockerWithImages([worker_prev, worker_latest])
    pr = _make_patch_run(docker)
    asyncio.run(pr._prune_old_worker_previous())
    assert "city-worker-aider:previous" in docker._removed


def test_prune_worker_previous_right_after_a_run():
    """Since 2026-12-17 a worker's :previous goes as soon as a newer :latest exists (7 worker
    images of 1-2 GB doubled the disk use after each full rebuild)."""
    worker_prev = _make_img("sha256:old1", ["city-worker-aider:previous"], created=NEW)
    worker_latest = _make_img("sha256:new1", ["city-worker-aider:latest"], created=NEW)
    docker = _FakeDockerWithImages([worker_prev, worker_latest])
    pr = _make_patch_run(docker)
    asyncio.run(pr._prune_old_worker_previous())
    assert "city-worker-aider:previous" in docker._removed


def test_prune_old_worker_previous_keeps_service_images():
    """Service images (city-app, city-db, city-planner, etc.) are NOT worker images."""
    for name in ("city-app", "city-db", "city-planner", "city-security"):
        prev = _make_img(f"sha256:p-{name}", [f"{name}:previous"], created=OLD)
        latest = _make_img(f"sha256:l-{name}", [f"{name}:latest"], created=NEW)
        docker = _FakeDockerWithImages([prev, latest])
        pr = _make_patch_run(docker)
        asyncio.run(pr._prune_old_worker_previous())
        assert f"{name}:previous" not in docker._removed, f"{name}:previous should be kept"


def test_prune_old_worker_previous_keeps_image_in_use_by_running_container():
    iid = "sha256:in-use"
    worker_prev = _make_img(iid, ["city-worker-codex:previous"], created=OLD)
    worker_latest = _make_img("sha256:new1", ["city-worker-codex:latest"], created=NEW)
    # The running container uses city-worker-codex:previous
    docker = _FakeDockerWithImages([worker_prev, worker_latest], running=["city-worker-codex:previous"])
    pr = _make_patch_run(docker)
    asyncio.run(pr._prune_old_worker_previous())
    assert "city-worker-codex:previous" not in docker._removed


def test_prune_old_worker_previous_keeps_when_same_id_as_latest():
    iid = "sha256:same"
    worker_prev = _make_img(iid, ["city-worker-aider:previous"], created=OLD)
    worker_latest = _make_img(iid, ["city-worker-aider:latest"], created=NEW)
    docker = _FakeDockerWithImages([worker_prev, worker_latest])
    pr = _make_patch_run(docker)
    asyncio.run(pr._prune_old_worker_previous())
    # same ID as :latest means :previous IS :latest (no separate image to remove)
    assert "city-worker-aider:previous" not in docker._removed


def test_prune_old_worker_previous_also_removes_scanner_images():
    scanner_prev = _make_img("sha256:old-s", ["city-scanner-nuclei:previous"], created=OLD)
    scanner_latest = _make_img("sha256:new-s", ["city-scanner-nuclei:latest"], created=NEW)
    docker = _FakeDockerWithImages([scanner_prev, scanner_latest])
    pr = _make_patch_run(docker)
    asyncio.run(pr._prune_old_worker_previous())
    assert "city-scanner-nuclei:previous" in docker._removed


# ---------------------------------------------------------------------------
# Watchdog disk_cleanup prunes old :previous images
# ---------------------------------------------------------------------------

class _FakeSvcWithDocker:
    def __init__(self, docker, records=None):
        self.docker = docker
        self.records = records or _Records()
        self.settings = FakeSettings()


class _Run:
    def __init__(self):
        self.lines = []
        self.findings = []

    def log(self, line):
        self.lines.append(str(line))

    def find(self, key, severity, title, detail=""):
        self.findings.append({"key": key, "severity": severity, "title": title})


def test_watchdog_disk_cleanup_removes_old_worker_previous(monkeypatch):
    async def run_cmd(cmd, **kw):
        if "--help" in cmd:
            return 0, "--max-used-space bytes\n"
        return 0, "pruned"

    monkeypatch.setattr(health, "run_cmd", run_cmd)

    worker_prev = _make_img("sha256:wp", ["city-worker-aider:previous"], created=OLD)
    worker_latest = _make_img("sha256:wl", ["city-worker-aider:latest"], created=NEW)
    docker = _FakeDockerWithImages([worker_prev, worker_latest])
    svc = _FakeSvcWithDocker(docker)
    run = _Run()

    asyncio.run(health.disk_cleanup(svc, run))
    assert "city-worker-aider:previous" in docker._removed


def test_watchdog_disk_cleanup_keeps_service_previous(monkeypatch):
    async def run_cmd(cmd, **kw):
        if "--help" in cmd:
            return 0, "--max-used-space bytes\n"
        return 0, "pruned"

    monkeypatch.setattr(health, "run_cmd", run_cmd)

    app_prev = _make_img("sha256:ap", ["city-app:previous"], created=OLD)
    app_latest = _make_img("sha256:al", ["city-app:latest"], created=NEW)
    docker = _FakeDockerWithImages([app_prev, app_latest])
    svc = _FakeSvcWithDocker(docker)
    run = _Run()

    asyncio.run(health.disk_cleanup(svc, run))
    assert "city-app:previous" not in docker._removed


def test_watchdog_disk_cleanup_uses_configurable_cache_cap(monkeypatch):
    captured = []

    async def run_cmd(cmd, **kw):
        captured.append(cmd)
        if "--help" in cmd:
            return 0, "--max-used-space bytes\n"
        return 0, "pruned"

    monkeypatch.setattr(health, "run_cmd", run_cmd)

    class BigCacheSettings:
        docker_build_cache_gb = 8

    docker = _FakeDockerWithImages([])
    svc = _FakeSvcWithDocker(docker)
    svc.settings = BigCacheSettings()
    run = _Run()

    asyncio.run(health.disk_cleanup(svc, run))
    builder_prune = next(c for c in captured if c[1:3] == ["builder", "prune"])
    assert "8gb" in builder_prune


# ---------------------------------------------------------------------------
# Needs-you box: disk-low item
# ---------------------------------------------------------------------------

def test_needs_you_shows_disk_low_item_when_state_is_set():
    records = _Records()
    records.state[patch.DISK_LOW_KEY] = {"free_gb": 3.5, "min_gb": 10, "run_id": 7}

    items = asyncio.run(needs_you(records))
    keys = {i["key"] for i in items}
    assert "patch-disk-low" in keys
    text = next(i["text"] for i in items if i["key"] == "patch-disk-low")
    assert "3.5" in text and "10" in text


def test_needs_you_no_disk_low_item_when_state_is_absent():
    records = _Records()
    items = asyncio.run(needs_you(records))
    assert "patch-disk-low" not in {i["key"] for i in items}


# ---------------------------------------------------------------------------
# Settings validation
# ---------------------------------------------------------------------------

def test_settings_docker_build_cache_gb_default():
    s = Settings()
    assert s.docker_build_cache_gb == 4


def test_settings_patch_min_free_gb_default():
    s = Settings()
    assert s.patch_min_free_gb == 10


def test_settings_docker_build_cache_gb_validation():
    s = Settings(docker_build_cache_gb=20)
    assert s.docker_build_cache_gb == 20
    with pytest.raises(ConfigError):
        Settings(docker_build_cache_gb=0)
    with pytest.raises(ConfigError):
        Settings(docker_build_cache_gb=200)


def test_settings_patch_min_free_gb_validation():
    s = Settings(patch_min_free_gb=5)
    assert s.patch_min_free_gb == 5
    with pytest.raises(ConfigError):
        Settings(patch_min_free_gb=0)
    with pytest.raises(ConfigError):
        Settings(patch_min_free_gb=500)
