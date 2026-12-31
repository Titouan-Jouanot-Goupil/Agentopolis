"""The command lines `city-security` and `city-tester`: what they ask of the running service, what
they print, and their exit codes, which the deploy script and the health checks read."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from city.security import cli as security
from city.tester import cli as tester

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


class Records:
    """A service that ends each task at the second look."""

    def __init__(self, status="done", runs=(), findings=(), state=()):
        self.status, self.runs, self.found, self.state = status, list(runs), list(findings), dict(state)
        self.asked, self.looks, self.closed = [], 0, False

    async def stask_create(self, kind, who, options):
        self.asked.append((kind, who, options))
        return 7

    async def stasks_recent(self, n):
        self.looks += 1
        ended = self.looks > 1
        return [{"id": 7, "kind": self.asked[0][0], "status": self.status if ended else "running", "started_at": NOW,
                 "error": "it broke" if ended and self.status == "failed" else None}]

    async def patch_runs(self, n):
        return [{"id": 3, "started_at": NOW, "log": "built\nrolled out", "result": "ok"},
                {"id": 2, "started_at": NOW - timedelta(days=1), "log": "last night", "result": "ok"}]

    async def patch_run(self, run_id):
        return next(r for r in await self.patch_runs(3) if r["id"] == run_id)

    async def scans_recent(self, n):
        return [{"log": "3 images scanned"}]

    async def test_runs(self, n):
        return self.runs if self.looks else [{"id": 10, "kind": "health", "result": "ok"}]

    async def test_run(self, run_id):
        return {"log": f"log of {run_id}"}

    async def findings_list(self, status, n):
        return [f for f in self.found if f["status"] == status]

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_delete(self, key):
        return self.state.pop(key, None) is not None


@pytest.fixture
def command(monkeypatch):
    """command(module, records, *arguments) -> exit code, with nothing real behind it."""
    real = asyncio.sleep

    def run(module, records, *argv):
        class Docker:
            async def close(self):
                records.closed = True

        async def opened():
            async def close():
                assert records.closed          # Docker first, then the database
            return records, close, Docker()
        monkeypatch.setattr(module, "_open", opened)
        monkeypatch.setattr(module.asyncio, "sleep", lambda s: real(0))
        monkeypatch.setattr(module.os, "umask", lambda mask: 0)
        return module.main(list(argv))
    return run


def test_patch_asks_for_what_was_typed_and_follows_its_own_run(command, capsys):
    records = Records()
    assert command(security, records, "patch", "--now", "--force", "--image", "city-app", "--image", "city-planner") == 0
    assert records.asked == [("patch", "cli", {"force": True, "only": ["city-app", "city-planner"], "drill_break": None,
                                               "keep_canary": False})]
    out = capsys.readouterr().out
    assert out.splitlines() == ["built", "rolled out", "patch: done", "patch run #3: ok"] and records.closed


@pytest.mark.parametrize("status,code", [("done", 0), ("failed", 1), ("cancelled", 1)])
def test_a_security_command_ends_like_its_task(command, capsys, status, code):
    assert command(security, Records(status), "scan") == code
    out = capsys.readouterr().out
    assert "3 images scanned" in out and f"scan: {status}" in out and ("it broke" in out) == (status == "failed")


def test_the_releases_are_printed_with_their_cool_down(command, capsys, monkeypatch):
    from city.security import service

    class Service:
        def __init__(self, *a):
            pass

        async def check_releases(self):
            return [{"tool": "Trivy", "installed": "1.0", "latest": "1.1", "newer": True, "cooldown_ends": NOW},
                    {"tool": "ttyd", "installed": "2", "newer": False, "cooldown_ends": None},
                    {"tool": "ZAP", "installed": "3", "error": "offline"}]
    monkeypatch.setattr(service, "SecurityService", Service)
    monkeypatch.setattr(security, "_settings", lambda: None)
    assert command(security, Records(), "releases") == 0
    assert capsys.readouterr().out.splitlines() == ["Trivy: 1.0 (1.1 is out, usable from 2026-12-23)", "ttyd: 2 (up to date)",
                                                    "ZAP: 3 (check failed: offline)"]


@pytest.mark.parametrize("module,service,word", [(security, "city.security.service", "health"),
                                                 (tester, "city.tester.service", "health-check")])
def test_the_health_checks_follow_the_heartbeat(monkeypatch, capsys, module, service, word):
    for age, code, said in ((None, 1, "no heartbeat yet"), (5.0, 0, "heartbeat 5 s ago"), (300.0, 1, "300 s")):
        monkeypatch.setattr(f"{service}.heartbeat_age", lambda age=age: age)
        assert module.main([word]) == code
        assert said in capsys.readouterr().out


@pytest.mark.parametrize("module", [security, tester])
def test_an_unknown_command_is_refused(module, capsys):
    for argv in ([], ["explode"]):
        with pytest.raises(SystemExit) as stop:
            module.main(argv)
        assert stop.value.code == 2


def test_the_drills_follow_every_drill_of_this_round(command, capsys):
    runs = [{"id": 12, "kind": "drill:quota", "result": "ok"}, {"id": 11, "kind": "drill:kill-job", "result": "failed"},
            {"id": 10, "kind": "drill:old", "result": "ok"}, {"id": 13, "kind": "health", "result": "ok"}]
    records = Records(runs=runs)
    assert command(tester, records, "drills", "--only", "quota", "--only", "kill-job") == 0
    assert records.asked == [("drills", "cli", {"only": ["quota", "kill-job"]})]
    out = capsys.readouterr().out.splitlines()
    assert out[-2:] == ["drill:kill-job: failed", "drill:quota: ok"] and "[drill:quota] log of 12" in out
    assert not any("old" in line or "health" in line for line in out)
    assert command(tester, Records("failed", runs), "health") == 1


def test_findings_open_or_all(command, capsys):
    found = [{"status": "open", "severity": "high", "source": "page", "title": "A page is down", "detail": "since noon"},
             {"status": "resolved", "severity": "low", "source": "zap", "title": "A header", "detail": ""}]
    assert command(tester, Records(findings=found), "findings") == 0
    out = capsys.readouterr().out
    assert "A page is down" in out and "since noon" in out and "A header" not in out
    command(tester, Records(findings=found), "findings", "--all")
    assert "A header" in capsys.readouterr().out
    command(tester, Records(), "findings")
    assert "no open findings" in capsys.readouterr().out


def test_pause_resume_and_drills_on(command, capsys):
    from city.tester.run import DRILLS_OFF_KEY, PAUSED_KEY

    records = Records(state={DRILLS_OFF_KEY: {"by": "a failed recovery"}})
    said = [(command(tester, records, word), capsys.readouterr().out.strip())
            for word in ("pause", "resume", "resume", "drills-on", "drills-on")]
    assert said == [(0, "tests paused: the running one stops now"), (0, "tests resumed"), (0, "tests were not paused"),
                    (0, "drills on again"), (0, "drills were on")]
    assert PAUSED_KEY not in records.state and DRILLS_OFF_KEY not in records.state
