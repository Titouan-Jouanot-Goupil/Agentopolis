import asyncio
from datetime import UTC, datetime

import pytest

from city.dispatcher.service import Dispatcher
from city.security.service import SecurityService
from city.tester import health
from city.tester.run import TestRun
from city.web.needs import needs_you


class FakeRecords:
    def __init__(self):
        self.state = {}
        self.paused = None
        self.tasks = []
        self.open_tasks = []
        self.workers = []
        self.jobs = []
        self.reviews = []
        self.patches = []
        self.events = []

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
        return self.open_tasks

    async def event(self, job_id, worker_id, kind, payload):
        self.events.append((kind, payload))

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


def test_unhealthy_restart_twice_then_red_incident_and_no_loop(monkeypatch):
    records = FakeRecords()
    svc = FakeSvc(records)
    state = bad_state()
    monkeypatch.setattr(health, "planner_session_active", lambda _: asyncio.sleep(0, result=False))

    async def body():
        await health.watchdog_services(svc, Run(), state)
        await health.watchdog_services(svc, Run(), state)
        assert len(records.tasks) == 1
        assert records.state[health.UNHEALTHY_KEY]["web"]["phase"] == "restart_requested"

        docker = FakeDocker()
        security = SecurityService(type("Settings", (), {"compose_project": "city"})(), records, docker)
        await security.do({"id": 1, "kind": "restart", "requested_by": "watchdog",
                           "options": {"service": "web"}})
        assert docker.restarted == ["web-1"]
        assert records.state[health.UNHEALTHY_KEY]["web"]["phase"] == "post_restart"

        run1 = Run()
        await health.watchdog_services(svc, run1, state)
        assert not any(f.severity == "critical" for f in run1.findings)
        run2 = Run()
        await health.watchdog_services(svc, run2, state)
        assert any(f.severity == "critical" for f in run2.findings)
        assert records.state[health.UNHEALTHY_KEY]["web"]["phase"] == "stopped"
        run3 = Run()
        await health.watchdog_services(svc, run3, state)
        assert any(f.severity == "critical" for f in run3.findings)
        before = len(records.tasks)
        await health.watchdog_services(svc, run3, state)
        assert len(records.tasks) == before

    asyncio.run(body())


class FakeDocker:
    def __init__(self, service="web", status="unhealthy", fail_restart=False):
        self.service = service
        self.status = status
        self.fail_restart = fail_restart
        self.restarted = []

    async def list(self, label, all_=True):
        return [{"Id": f"{self.service}-1", "Labels": {"com.docker.compose.service": self.service,
                                           "com.docker.compose.container-number": "1"}}]

    async def inspect(self, cid):
        return {"State": {"Status": "running", "Health": {"Status": self.status}}}

    async def restart(self, cid):
        if self.fail_restart:
            raise RuntimeError("restart failed")
        self.restarted.append(cid)


def test_watchdog_restart_skips_a_recovered_service():
    records = FakeRecords()
    records.state[health.UNHEALTHY_KEY] = {
        "web": {"phase": "restart_requested", "checks": 2, "restart_requested": True}
    }
    docker = FakeDocker(status="healthy")
    security = SecurityService(type("Settings", (), {"compose_project": "city"})(), records, docker)

    asyncio.run(security.do({"id": 1, "kind": "restart", "requested_by": "watchdog",
                             "options": {"service": "web"}}))
    assert docker.restarted == []
    assert "web" not in records.state[health.UNHEALTHY_KEY]


def test_watchdog_restart_skips_a_cleared_request():
    records = FakeRecords()
    docker = FakeDocker()
    security = SecurityService(type("Settings", (), {"compose_project": "city"})(), records, docker)

    asyncio.run(security.do({"id": 1, "kind": "restart", "requested_by": "watchdog",
                             "options": {"service": "web"}}))
    assert docker.restarted == []
    assert records.state == {}


def test_security_defers_planner_restart_if_admin_session_started(monkeypatch):
    records = FakeRecords()
    records.state[health.UNHEALTHY_KEY] = {
        "planner": {"phase": "restart_requested", "checks": 2, "restart_requested": True}
    }
    settings = type("Settings", (), {"compose_project": "city", "planner_idle_minutes": 10})()
    docker = FakeDocker(service="planner")
    security = SecurityService(settings, records, docker)
    monkeypatch.setattr(health, "planner_session_active", lambda _: asyncio.sleep(0, result=True))

    asyncio.run(security.do({"id": 1, "kind": "restart", "requested_by": "watchdog",
                             "options": {"service": "planner"}}))
    entry = records.state[health.UNHEALTHY_KEY]["planner"]
    assert docker.restarted == []
    assert entry["phase"] == "deferred" and entry["checks"] == 2
    assert not entry["restart_requested"]


def test_failed_watchdog_restart_becomes_a_red_incident(monkeypatch):
    records = FakeRecords()
    records.state[health.UNHEALTHY_KEY] = {
        "web": {"phase": "restart_requested", "checks": 2, "restart_requested": True}
    }
    security = SecurityService(type("Settings", (), {"compose_project": "city"})(), records,
                               FakeDocker(fail_restart=True))
    monkeypatch.setattr(health, "planner_session_active", lambda _: asyncio.sleep(0, result=False))

    async def body():
        await security.do({"id": 1, "kind": "restart", "requested_by": "watchdog",
                           "options": {"service": "web"}})
        run = Run()
        await health.watchdog_services(FakeSvc(records), run, bad_state())
        assert any(f.severity == "critical" for f in run.findings)
        assert records.state[health.UNHEALTHY_KEY]["web"]["phase"] == "restart_failed"

    asyncio.run(body())


@pytest.mark.parametrize("kind", ["backup", "patch"])
def test_watchdog_does_not_restart_db_during_backup_or_patch(monkeypatch, kind):
    records = FakeRecords()
    records.open_tasks = [{"kind": kind, "status": "running"}]
    svc = FakeSvc(records)
    state = {
        "db": {"status": "running", "health": "unhealthy"},
        **bad_state(),
    }
    monkeypatch.setattr(health, "planner_session_active", lambda _: asyncio.sleep(0, result=False))

    async def body():
        await health.watchdog_services(svc, Run(), state)
        await health.watchdog_services(svc, Run(), state)
        assert [task[2]["service"] for task in records.tasks] == ["web"]
        assert "db" not in records.state.get(health.UNHEALTHY_KEY, {})

    asyncio.run(body())


def test_planner_active_session_allows_restart_only_after_three_checks(monkeypatch):
    records = FakeRecords()
    svc = FakeSvc(records)
    state = {"planner": {"status": "running", "health": "unhealthy"}}
    monkeypatch.setattr(health, "planner_session_active", lambda _: asyncio.sleep(0, result=True))

    async def body():
        for _ in range(2):
            await health.watchdog_services(svc, Run(), state)
        assert not records.tasks
        await health.watchdog_services(svc, Run(), state)
        assert records.tasks[0][2]["service"] == "planner"

    asyncio.run(body())


def test_dispatcher_leaves_watchdog_restart_for_security_service():
    class Queue:
        def __init__(self):
            self.excluded = None

        async def stask_claim(self, kinds, *, exclude_requested_by=()):
            self.excluded = tuple(exclude_requested_by)
            return None

    dispatcher = object.__new__(Dispatcher)
    dispatcher.records = Queue()
    dispatcher.restarts = set()
    asyncio.run(dispatcher.start_restarts())
    assert dispatcher.records.excluded == ("watchdog",)


def test_security_service_claims_only_watchdog_restarts(monkeypatch):
    class Queue(FakeRecords):
        def __init__(self):
            super().__init__()
            self.claims = []
            self.admin_task = {"id": 1, "kind": "restart", "requested_by": "admin",
                               "options": {"service": "security"}}

        async def stask_claim(self, kinds, *, exclude_requested_by=(), only_requested_by=()):
            self.claims.append((tuple(kinds), tuple(only_requested_by)))
            if "restart" in kinds and only_requested_by == ("watchdog",):
                return None
            return self.admin_task if "restart" in kinds else None

    records = Queue()
    settings = type("Settings", (), {"security_nightly_utc": "23:59"})()
    security = SecurityService(settings, records, FakeDocker())
    monkeypatch.setattr("city.security.service.patch.finish_self_update", lambda *_args, **_kwargs: asyncio.sleep(0))

    async def body():
        assert await security.step() is False
        assert records.claims == [
            (("scan", "patch", "rollback", "backup", "full_stop"), ()),
            (("restart",), ("watchdog",)),
        ]
        assert records.tasks == []

    asyncio.run(body())


def test_disk_95_pauses_and_90_resumes(monkeypatch, tmp_path):
    records = FakeRecords()
    svc = FakeSvc(records)
    svc.settings.projects_dir = str(tmp_path)
    svc.settings.previews_dir = str(tmp_path)
    svc.settings.jobs_cleanup_days = 30
    svc.settings.jobs_archive_days = 90
    svc.settings.previews_keep_days = 2
    cleanups = []

    async def cleanup(_svc, _run):
        cleanups.append(True)

    monkeypatch.setattr(health, "disk_cleanup", cleanup)

    class Stat:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 15

    class Full:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 5

    monkeypatch.setattr(health.os, "statvfs", lambda path: Stat)
    async def body():
        run = Run()
        await health.watchdog_disk(svc, run, {"disk": "/disk"})
        await health.watchdog_disk(svc, run, {"disk": "/disk"})
        assert len(cleanups) == 1
        assert health.disk_findings(run, {"disk": "/disk"})["disk"] == 85.0
        assert run.findings[-1].severity == "medium"

        monkeypatch.setattr(health.os, "statvfs", lambda path: Full)
        run = Run()
        await health.watchdog_disk(svc, run, {"disk": "/disk"})
        assert records.paused["reason"] == "disk-full"
        assert any(f.severity == "critical" for f in run.findings)

        class Low:
            f_blocks = 100
            f_frsize = 1
            f_bavail = 11
        monkeypatch.setattr(health.os, "statvfs", lambda path: Low)
        await health.watchdog_disk(svc, Run(), {"disk": "/disk"})
        assert records.paused is None

    asyncio.run(body())


def test_disk_cleanup_prunes_docker_and_requests_dispatcher_cleanup(monkeypatch):
    records = FakeRecords()
    svc = FakeSvc(records)
    calls = []

    async def run_cmd(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return 0, "pruned"

    monkeypatch.setattr(health, "run_cmd", run_cmd)
    run = Run()

    asyncio.run(health.disk_cleanup(svc, run))
    assert [call[0][1:3] for call in calls if call[0][1:2] != ["buildx"]] == [["image", "prune"], ["builder", "prune"]]
    assert records.state[health.CLEANUP_REQUEST_KEY] == {"requested": True}
    assert any("dispatcher" in line for line in run.lines)


def test_dispatcher_runs_requested_cleanup_immediately(monkeypatch):
    records = FakeRecords()
    records.state["watchdog_cleanup_now"] = {"requested": True}
    dispatcher = object.__new__(Dispatcher)
    dispatcher.records = records
    called = []

    async def prune_jobs(*, force=False):
        called.append(("jobs", force))

    async def prune_previews():
        called.append(("previews",))

    monkeypatch.setattr(Dispatcher, "prune_jobs", lambda self, *, force=False: prune_jobs(force=force))
    monkeypatch.setattr(Dispatcher, "prune_previews", lambda self: prune_previews())
    asyncio.run(dispatcher.run_watchdog_cleanup())
    assert called == [("jobs", True), ("previews",)]
    assert "watchdog_cleanup_now" not in records.state


def test_disk_threshold_does_not_replace_or_resume_another_pause(monkeypatch, tmp_path):
    records = FakeRecords()
    records.paused = {"reason": "patching", "by": "patch run"}
    svc = FakeSvc(records)
    svc.settings.projects_dir = str(tmp_path)
    svc.settings.previews_dir = str(tmp_path)
    svc.settings.jobs_cleanup_days = 30
    svc.settings.jobs_archive_days = 90
    svc.settings.previews_keep_days = 2

    class Full:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 5

    class Lower:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 11

    monkeypatch.setattr(health.os, "statvfs", lambda path: Full)
    async def body():
        await health.watchdog_disk(svc, Run(), {"disk": "/disk"})
        assert records.paused["reason"] == "patching"
        monkeypatch.setattr(health.os, "statvfs", lambda path: Lower)
        await health.watchdog_disk(svc, Run(), {"disk": "/disk"})
        assert records.paused["reason"] == "patching"

    asyncio.run(body())


def test_disk_drill_volume_does_not_trigger_city_disk_actions(monkeypatch, tmp_path):
    records = FakeRecords()
    svc = FakeSvc(records)
    svc.settings.projects_dir = str(tmp_path)
    svc.settings.previews_dir = str(tmp_path)
    svc.settings.jobs_cleanup_days = 30
    svc.settings.jobs_archive_days = 90
    svc.settings.previews_keep_days = 2
    cleanups = []

    async def cleanup(_svc, _run):
        cleanups.append(True)

    class CityDisk:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 50

    class DrillDisk:
        f_blocks = 100
        f_frsize = 1
        f_bavail = 1

    monkeypatch.setattr(health, "disk_cleanup", cleanup)
    monkeypatch.setattr(health.os, "statvfs", lambda path: DrillDisk if path == "/drill" else CityDisk)
    asyncio.run(health.watchdog_disk(svc, Run(), {"disk": "/city", "drill volume": "/drill"}))
    assert not cleanups
    assert records.paused is None


def test_needs_you_reports_job_login_and_all_workers_with_ready_jobs():
    records = FakeRecords()
    records.workers = [
        {"id": 1, "slug": "codex", "name": "Codex", "adapter": "codex", "status": "error",
         "last_error": "worker failed", "test_error": None, "test_result": None, "config": {"enabled": True}},
        {"id": 2, "slug": "aider", "name": "Aider", "adapter": "aider", "status": "sleeping",
         "resets_at": datetime(2026, 12, 14, tzinfo=UTC), "config": {"enabled": True}},
    ]
    records.jobs = [
        {"status": "ready"},
        {"status": "failed", "worker_id": 1, "last_error": "not signed in with ChatGPT"},
    ]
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
    assert "2026-12-14" in next(i["text"] for i in items if i["key"] == "all-workers-unavailable")
    assert records.state == {}


def test_needs_you_excludes_drill_workers_and_requires_auth_or_limit_streak():
    records = FakeRecords()
    records.workers = [
        {"id": 1, "slug": "drill-a", "name": "Drill worker", "adapter": "drill", "status": "sleeping",
         "config": {"enabled": True}},
    ]
    records.jobs = [{"status": "ready"}]
    records.reviews = [
        {"status": "failed", "error": "build failed"},
        {"status": "failed", "error": "network failed"},
        {"status": "failed", "error": "test failed"},
    ]
    items = asyncio.run(needs_you(records))
    assert "all-workers-unavailable" not in {i["key"] for i in items}
    assert "planner-reviews-failed" not in {i["key"] for i in items}


def test_needs_you_catches_a_worker_test_that_says_not_signed_in():
    records = FakeRecords()
    records.workers = [
        {"id": 1, "slug": "codex", "name": "Codex", "status": "idle",
         "test_error": "not signed in with ChatGPT", "config": {"enabled": True}},
    ]
    items = asyncio.run(needs_you(records))
    assert "worker-login:codex" in {i["key"] for i in items}


def test_needs_you_reports_three_pro_limit_runs_even_without_error_text():
    records = FakeRecords()
    records.reviews = [{"status": "limit", "error": None} for _ in range(3)]
    items = asyncio.run(needs_you(records))
    assert "planner-reviews-failed" in {i["key"] for i in items}
