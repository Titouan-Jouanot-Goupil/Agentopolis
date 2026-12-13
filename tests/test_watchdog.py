import asyncio
from pathlib import Path

from city.security.service import SecurityService
from city.tester import health
from city.tester.run import TestRun
from city.web.needs import needs_you


class FakeRecords:
    def __init__(self):
        self.state = {}
        self.paused = None
        self.tasks = []
        self.workers = []
        self.jobs = []
        self.reviews = []
        self.patches = []

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_delete(self, key):
        self.state.pop(key, None)

    async def stask_create(self, kind, who, options=None):
        self.tasks.append((kind, who, options))
        return len(self.tasks)

    async def stasks_open(self):
        return []

    async def claims_paused(self):
        return self.paused

    async def claims_pause(self, reason, by):
        self.paused = {"reason": reason, "by": by}

    async def claims_resume(self):
        self.paused = None

    async def patch_running(self):
        return None

    async def workers_list(self, include_removed=False):
        return self.workers

    async def job_list(self, status=None, limit=200):
        if status is None:
            return self.jobs
        return [job for job in self.jobs if job["status"] == status]

    async def reviews_recent(self, limit=10):
        return self.reviews[:limit]

    async def patch_runs(self, limit=10):
        return self.patches[:limit]

    async def stask_finish(self, task_id, ok, error=None):
        return None


class FakeSettings:
    planner_idle_minutes = 10


class FakeSvc:
    def __init__(self, records):
        self.records = records
        self.settings = FakeSettings()


class Run:
    def __init__(self):
        self.findings = []
        self.lines = []

    def find(self, key, severity, title, detail=""):
        self.findings.append(type("Finding", (), {"key": key, "severity": severity,
                                                   "title": title, "detail": detail})())

    def log(self, line):
        self.lines.append(str(line))


def bad_state():
    return {"web": {"status": "running", "health": "unhealthy", "restarts": 0,
                    "started": None, "exit": None}}


def test_unhealthy_restart_twice_then_no_loop(monkeypatch):
    records = FakeRecords()
    svc = FakeSvc(records)
    state = bad_state()
    monkeypatch.setattr(health, "planner_session_active", lambda _: asyncio.sleep(0, result=False))

    async def body():
        run = Run()
        await health.watchdog_services(svc, run, state)
        await health.watchdog_services(svc, run, state)
        assert len(records.tasks) == 1

        saved = await records.state_get(health.UNHEALTHY_KEY)
        saved["web"] = {"phase": "post_restart", "checks": 0, "restart_requested": True, "stopped": False}
        await records.state_set(health.UNHEALTHY_KEY, saved)

        run1 = Run()
        await health.watchdog_services(svc, run1, state)
        assert not any(f.severity == "critical" for f in run1.findings)
        run2 = Run()
        await health.watchdog_services(svc, run2, state)
        assert any(f.severity == "critical" for f in run2.findings)
        before = len(records.tasks)
        await health.watchdog_services(svc, run2, state)
        assert len(records.tasks) == before

    asyncio.run(body())


def test_disk_95_pauses_and_90_resumes(monkeypatch, tmp_path):
    records = FakeRecords()
    svc = FakeSvc(records)
    svc.settings.projects_dir = str(tmp_path)
    svc.settings.previews_dir = str(tmp_path)
    svc.settings.jobs_cleanup_days = 30
    svc.settings.jobs_archive_days = 90
    svc.settings.previews_keep_days = 2
    monkeypatch.setattr(health, "disk_cleanup", lambda _svc, _run: asyncio.sleep(0))

    class Stat:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 5

    monkeypatch.setattr(health.os, "statvfs", lambda path: Stat)
    async def body():
        run = Run()
        await health.watchdog_disk(svc, run, {"disk": "/disk"})
        assert records.paused["reason"] == "disk-full"
        assert any(f.severity == "critical" for f in run.findings)

        class Low:
            f_blocks = 100
            f_frsize = 1
            f_bavail = 15
        monkeypatch.setattr(health.os, "statvfs", lambda path: Low)
        await health.watchdog_disk(svc, Run(), {"disk": "/disk"})
        assert records.paused is None

    asyncio.run(body())


def test_security_restart_sets_post_restart_state():
    class Docker:
        def __init__(self):
            self.restarted = []

        async def list(self, label, all_=True):
            return [{"Id": "web-1", "Labels": {"com.docker.compose.service": "web",
                                               "com.docker.compose.container-number": "1"}}]

        async def restart(self, cid):
            self.restarted.append(cid)

    records = FakeRecords()
    records.state["watchdog_unhealthy"] = {"web": {"phase": "restart_requested", "checks": 2}}
    docker = Docker()
    settings = type("Settings", (), {"compose_project": "city"})()
    svc = SecurityService(settings, records, docker)

    async def event(*args):
        return None

    records.event = event
    asyncio.run(svc.do({"id": 1, "kind": "restart", "options": {"service": "web"}}))
    assert docker.restarted == ["web-1"]
    assert records.state["watchdog_unhealthy"]["web"]["phase"] == "post_restart"


def test_needs_you_reports_admin_only_cases():
    records = FakeRecords()
    records.workers = [
        {"slug": "codex", "name": "Codex", "status": "error", "last_error": "not signed in",
         "test_error": "not signed in", "test_result": None, "config": {"enabled": True}},
    ]
    records.jobs = [{"status": "ready"}]
    records.reviews = [
        {"status": "failed", "error": "Claude login expired"},
        {"status": "failed", "error": "Claude login expired"},
        {"status": "failed", "error": "Claude login expired"},
    ]
    records.patches = [{"result": "failed"}, {"result": "failed"}]
    items = asyncio.run(needs_you(records))
    keys = {item["key"] for item in items}
    assert "worker-login:codex" in keys
    assert "all-workers-unavailable" in keys
    assert "planner-reviews-failed" in keys
    assert "patch-failed-twice" in keys
