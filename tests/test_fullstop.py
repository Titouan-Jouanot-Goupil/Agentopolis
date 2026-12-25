"""Full stop (city/fullstop.py, the security service's full_stop task, ops/wake.py)."""

import asyncio
import importlib.util
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from city import fullstop
from city.dispatcher.docker import service_of
from city.security import service

OPS = Path(__file__).resolve().parent.parent / "ops"
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
# The app image (where patch runs test) has no ops/: those tests run in a checkout only.
needs_ops = pytest.mark.skipif(not (OPS / "wake.py").exists(), reason="ops/ is not in this image")


def container(cid, svc=None, role=None, state="running"):
    labels = {}
    if svc:
        labels = {"com.docker.compose.service": svc, "com.docker.compose.container-number": "1",
                  "com.docker.compose.project": "city"}
    if role:
        labels["city.role"] = role
    return {"Id": cid, "Names": [f"/{cid}"], "State": state, "Labels": labels}


def test_wake_time_bounds_and_parsing():
    assert fullstop.check_wake(NOW + timedelta(minutes=14), NOW) is not None
    assert fullstop.check_wake(NOW + timedelta(minutes=15), NOW) is None
    assert fullstop.check_wake(NOW + timedelta(days=90), NOW) is None
    assert fullstop.check_wake(NOW + timedelta(days=91), NOW) is not None
    assert fullstop.parse_wake("2027-01-05T08:00") == datetime(2027, 1, 5, 8, 0, tzinfo=UTC)   # form value: UTC
    assert fullstop.parse_wake("2027-01-05T08:00:00Z").tzinfo is not None
    with pytest.raises(ValueError):
        fullstop.parse_wake("soon")


def test_timer_heartbeat(tmp_path):
    assert not fullstop.timer_ok(NOW, tmp_path)
    beat = tmp_path / fullstop.HEARTBEAT_FILE
    beat.write_text("x")
    fresh = datetime.fromtimestamp(beat.stat().st_mtime, UTC)
    assert fullstop.timer_ok(fresh + timedelta(minutes=10), tmp_path)
    assert not fullstop.timer_ok(fresh + timedelta(minutes=16), tmp_path)


def test_stop_order_dispatcher_first_jobs_next_db_last_self_excluded():
    cs = [container("db1", "db"), container("web1", "web"), container("sec1", "security"),
          container("job1", "worker", role="job"), container("disp1", "dispatcher"),
          container("plan1", "planner"), container("old", "tester", state="exited"), container("test1", "tester")]
    order = [c["Id"] for c in fullstop.stop_order(cs, service_of)]
    assert order == ["disp1", "job1", "test1", "plan1", "web1", "db1"]


class Records:
    def __init__(self, patch=None):
        self.state, self.finished, self.patch = {}, [], patch

    async def patch_running(self):
        return self.patch

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_get(self, key):
        return self.state.get(key)

    async def stask_finish(self, task_id, ok, error=None):
        self.finished.append((task_id, ok, error))


class Docker:
    def __init__(self, containers):
        self.containers, self.stopped = containers, []

    async def running(self):
        return self.containers

    async def stop(self, cid, stop_timeout=20):
        self.stopped.append(cid)


def run_full_stop(tmp_path, monkeypatch, records, wake_at):
    monkeypatch.setattr(fullstop, "WAKE_DIR", tmp_path)
    pushes = []

    async def push(self, title, body):
        pushes.append(title)
    monkeypatch.setattr(service.SecurityService, "_push", push)
    docker = Docker([container("sec1", "security"), container("db1", "db"), container("disp1", "dispatcher"),
                     container("job1", role="job")])
    svc = service.SecurityService(type("S", (), {"base_path": "/city"})(), records, docker)
    asyncio.run(svc.do({"id": 7, "kind": "full_stop", "requested_by": "admin", "options": {"wake_at": wake_at}}))
    return docker, pushes


def test_full_stop_writes_the_wake_file_pushes_then_stops_everything_itself_last(tmp_path, monkeypatch):
    records = Records()
    docker, pushes = run_full_stop(tmp_path, monkeypatch, records, "2027-01-05T08:00:00+00:00")
    assert (tmp_path / "wake-at").read_text().strip() == "2027-01-05T08:00:00+00:00"
    assert records.state["full_stop"]["wake_at"] == "2027-01-05T08:00:00+00:00"
    assert pushes == ["City stopping"] and records.finished == [(7, True, None)]
    assert docker.stopped == ["disp1", "job1", "db1", "sec1"]


def test_full_stop_refused_during_a_patch_run_or_without_a_time(tmp_path, monkeypatch):
    records = Records(patch={"id": 3})
    docker, pushes = run_full_stop(tmp_path, monkeypatch, records, "2027-01-05T08:00:00+00:00")
    assert docker.stopped == [] and not records.finished[0][1] and not (tmp_path / "wake-at").exists()
    records = Records()
    docker, pushes = run_full_stop(tmp_path, monkeypatch, records, "never")
    assert docker.stopped == [] and records.finished[0][2] == "no valid wake time"


def test_back_from_full_stop_once(tmp_path, monkeypatch):
    monkeypatch.setattr(fullstop, "WAKE_DIR", tmp_path)
    (tmp_path / "wake-at").write_text("2027-01-05T08:00:00+00:00\n")
    pushes = []

    async def push(self, title, body):
        pushes.append(title)
    monkeypatch.setattr(service.SecurityService, "_push", push)
    records = Records()
    records.state["full_stop"] = {"wake_at": "2027-01-05T08:00:00+00:00", "stopped_at": "2026-12-20T12:00:00+00:00"}
    svc = service.SecurityService(type("S", (), {"base_path": "/city"})(), records, None)
    asyncio.run(svc.back_from_full_stop())
    asyncio.run(svc.back_from_full_stop())
    assert pushes == ["City is back"] and records.state["full_stop"]["back_at"]
    assert not (tmp_path / "wake-at").exists()


def run_wake(tmp_path, *args):
    """ops/wake.py with CITY_ROOT in tmp_path and a fake `docker` that records its arguments."""
    root = tmp_path / "city"
    (root / "app").mkdir(parents=True, exist_ok=True)
    fake = tmp_path / "fake_docker.py"
    fake.write_text(f"import sys\nopen({str(tmp_path / 'calls')!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")
    env = {**os.environ, "CITY_ROOT": str(root), "CITY_DOCKER": f"{sys.executable} {fake}"}
    out = subprocess.run([sys.executable, str(OPS / "wake.py"), *args], env=env, capture_output=True, text=True)
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return out.returncode, calls, root / "wake"


@needs_ops
def test_wake_script_waits_wakes_when_due_and_on_demand(tmp_path):
    code, calls, wake = run_wake(tmp_path)                   # no wake file: heartbeat only
    assert code == 0 and calls == [] and (wake / "timer-ok").exists()
    (wake / "wake-at").write_text((datetime.now(UTC) + timedelta(hours=1)).isoformat())
    code, calls, _ = run_wake(tmp_path)                      # not yet
    assert calls == []
    (wake / "wake-at").write_text((datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    code, calls, _ = run_wake(tmp_path)                      # due
    assert code == 0 and calls == ["compose up -d"] and "waking the city" in (wake / "wake.log").read_text()
    (wake / "wake-at").unlink()
    code, calls, _ = run_wake(tmp_path, "--now")              # early wake, no file needed
    assert calls == ["compose up -d", "compose up -d"]


@needs_ops
def test_wake_units_are_installed_with_the_status_units():
    spec = importlib.util.spec_from_file_location("status_for_wake", OPS / "status.py")
    status = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(status)
    assert {"city-wake.timer", "city-wake.service"} <= set(status.USER_UNITS)
    assert "city-wake.timer" in status.STARTED_UNITS
    timer = (OPS / "systemd" / "user" / "city-wake.timer").read_text()
    assert "OnUnitActiveSec=5min" in timer and "Persistent=true" in timer
    assert "ops/wake.py" in (OPS / "systemd" / "user" / "city-wake.service").read_text()
