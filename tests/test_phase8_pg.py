"""Phase 8 against PostgreSQL: the tester's tables (test runs, findings), the
shared security task queue split by kind, the drill jobs (the real drill
adapter, run by the fake Docker of phase 5) while the tester holds the queue,
the OOM and lost-network outcomes, and the Tests panel of the Security page."""

import asyncio
import http.server
import subprocess
import threading

import httpx
import pytest

from city.dispatcher import job_runs
from city.dispatcher.service import Dispatcher
from city.security.service import KINDS as SECURITY_KINDS
from city.tester import drills, run as tester_run, website
from city.tester.run import Finding, TestRun, sync_findings
from city.tester.service import KINDS as TESTER_KINDS

from .conftest import needs_pg, open_records
from .test_phase4_pg import admin_session, city  # noqa: F401 - the fixture
from .test_phase5_pg import Phase5Docker, run_jobs, setup, start_city, workers

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = needs_pg


def drill_workers(settings):
    from pathlib import Path

    for slug in drills.WORKERS:
        text = drills.WORKER_FILE.format(letter=slug[-1].upper(), enabled="true", max_running=1)
        (Path(settings.workers_dir) / f"{slug}.toml").write_text(text)


def test_tester_records(pg_dsn, tmp_path, monkeypatch):
    requests = tmp_path / "requests"
    requests.mkdir()
    monkeypatch.setattr(tester_run.report, "REQUESTS", requests)

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            # test runs: started, flushed, finished; the latest of each kind
            run = await TestRun(records, "health", "schedule").start()
            run.log("checking")
            run.find("disk", "high", "Disk nearly full", "/srv/city at 95%")
            run.find("memory", "low", "Memory tight")
            await run.flush()
            row = await records.test_run(run.run_id)
            assert row["result"] is None and "checking" in row["log"]
            assert await run.finish() == "findings"
            row = await records.test_run(run.run_id)
            assert row["result"] == "findings" and row["finished_at"] and row["summary"]["findings"] == 2
            ok = await TestRun(records, "health", "cli").start()
            assert await ok.finish() == "ok"
            assert (await records.test_last())["health"]["id"] == ok.run_id
            for name, result in (("kill-job", "ok"), ("kill-job", "failed"), ("kill-job", "ok"), ("disk", "ok")):
                r = await TestRun(records, f"drill:{name}", "drills").start()
                await r.finish(result)
            hist = await records.drill_history(2)
            assert [r["result"] for r in hist["kill-job"]] == ["ok", "failed"]       # newest first
            assert [r["result"] for r in hist["disk"]] == ["ok"]
            dangling = await TestRun(records, "attack", "schedule").start()
            assert await records.tests_interrupted() == 1
            assert (await records.test_run(dangling.run_id))["result"] == "failed"

            # findings: new, seen again, resolved; reported once
            found = [Finding("header:x-frame-options", "medium", "X-Frame-Options missing"),
                     Finding("port:8080", "high", "Port 8080 is open"),
                     Finding("header:server", "low", "Server header shows a version")]
            result = await sync_findings(records, "website", found, log=lambda _: None)
            assert len(result["new"]) == 3 and result["resolved"] == 0 and result["report"] == (True, "requested")
            sent = list(requests.glob("*-finding-*.json"))
            assert len(sent) == 1
            text = sent[0].read_text()
            assert "X-Frame-Options missing" in text and "Port 8080" in text and "Server header" not in text
            assert await records.findings_counts() == {"medium": 1, "high": 1, "low": 1}
            # the same run again: nothing new, nothing reported twice
            result = await sync_findings(records, "website", found, log=lambda _: None)
            assert result["new"] == [] and result["report"] is None and len(list(requests.glob("*.json"))) == 1
            # a partial run (no port scan) resolves only what it looked at
            result = await sync_findings(records, "website", found[:1], scope=["header:"], log=lambda _: None)
            assert result["resolved"] == 1
            assert {f["key"] for f in await records.findings_list()} == {"header:x-frame-options", "port:8080"}
            # another source never resolves the website's findings
            await records.findings_sync("health", [{"key": "disk", "severity": "high", "title": "Disk",
                                                    "detail": ""}])
            assert len(await records.findings_list()) == 3
            # a finding that comes back is open again (one row) and reported again
            await records.findings_sync("website", [], scope=["header:"])
            assert {f["key"] for f in await records.findings_list("resolved")} >= {"header:x-frame-options"}
            again = await records.findings_sync("website", [found[0].row()], scope=["header:"])
            assert [f["key"] for f in again["new"]] == ["header:x-frame-options"]
            assert sorted(f["key"] for f in await records.findings_unreported()) == ["disk", "header:x-frame-options"]

            # one task queue, two services: each claims only its own kinds
            t_scan = await records.stask_create("scan", "alice")
            t_drills = await records.stask_create("drills", "alice", {"only": ["disk"]})
            claimed = await records.stask_claim(TESTER_KINDS)
            assert claimed["id"] == t_drills and claimed["options"] == {"only": ["disk"]}
            assert await records.stask_claim(TESTER_KINDS) is None
            assert (await records.stask_claim(SECURITY_KINDS))["id"] == t_scan
            assert await records.stasks_interrupted(TESTER_KINDS, "the tester") == 1
            status = {t["id"]: t for t in await records.stasks_recent()}
            assert status[t_drills]["status"] == "failed" and status[t_scan]["status"] == "running"
            # the table counts a restore test compares
            counts = await records.table_counts()
            assert counts["findings"] == 4 and counts["test_runs"] >= 7
        finally:
            await pool.close()

    asyncio.run(body())


class OOMDocker(Phase5Docker):
    """A container 'killed' here hit its memory cap (OOMKilled)."""

    async def inspect(self, cid):
        return {"State": {"OOMKilled": bool(self.procs.get(cid, {}).get("killed"))}}


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_drill_jobs_run_while_the_tester_holds_the_queue(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setattr(job_runs, "WATCH_SECONDS", 0.3)
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})
    drill_workers(settings)

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = OOMDocker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            ws = await workers(records)
            assert ws["drill-a"]["capabilities"] == ["drill"] and ws["drill-a"]["cost_class"] == "free"

            # The tester holds the queue: only the drill job starts.
            await records.claims_pause("testing", "crash drills (test run #1)")
            cheap = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            drill = await records.job_create(pid, "Drill: quota", "steps: 2\nstep_seconds: 0.1\nfault: quota",
                                             capability="drill", priority=100)
            assert await run_jobs(d) == 1
            job = await records.job_get(drill)
            first = job["worker_slug"]
            assert (job["status"], job["pause_reason"]) == ("ready", "quota"), job["last_error"]
            assert (await records.job_get(cheap))["status"] == "ready"
            assert (await workers(records))[first]["status"] == "sleeping"

            # The other drill worker picks it up from the commit and finishes it.
            assert await run_jobs(d) == 1
            job = await records.job_get(drill)
            assert job["status"] == "in_review" and job["worker_slug"] != first, job["last_error"]
            assert job["report"]["outcome"] == "changes"
            work = tmp_path / "projects" / "demo" / "work" / str(drill)
            assert (work / "DRILL-1.md").exists() and (work / "DRILL-2.md").exists()
            assert (work / ".drill-fault-quota").exists()
            assert (await records.job_get(cheap))["status"] == "ready"

            # A drill job past its memory cap: only it stops, and it goes back to ready.
            oom = await records.job_create(pid, "Drill: memory", "steps: 1\nfault: memory", capability="drill",
                                           priority=100)
            other = next(s for s in drills.WORKERS if s != first)
            docker.kill = {other}
            assert await run_jobs(d) == 1
            job = await records.job_get(oom)
            assert (job["status"], job["pause_reason"]) == ("ready", "oom"), job["last_error"]
            assert "hit its memory cap" in job["last_error"]
            requeued = next(e for e in await records.events_for_job(oom) if e["kind"] == "requeued")
            assert requeued["payload"]["reason"] == "oom"
            assert await records.job_cancel(oom)
            docker.kill = set()

            # Claims back: the waiting job runs.
            await records.claims_resume()
            assert await run_jobs(d) == 1
            assert (await records.job_get(cheap))["status"] == "in_review"
        finally:
            await pool.close()

    asyncio.run(body())


@pytest.fixture
def model_server():
    """A stand-in for the model server: answers every GET with 200."""
    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"version": "0"}')

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/api/version"
    server.shutdown()


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_a_worker_that_loses_its_network_sleeps_and_the_job_waits(pg_dsn, tmp_path, monkeypatch, model_server):
    monkeypatch.setattr(job_runs, "WATCH_SECONDS", 0.3)
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})
    drill_workers(settings)

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            await records._exec("UPDATE workers SET status = 'disabled' WHERE slug = 'drill-b'")
            docker.env = {"drill-a": {"CITY_DRILL_PING": "http://127.0.0.1:9/"},     # nothing listens there
                          "drill-b": {"CITY_DRILL_PING": model_server}}
            job_id = await records.job_create(pid, "Drill: offline", "steps: 2\nstep_seconds: 0.1\n"
                                              "check_network: yes", capability="drill", priority=100)
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"]) == ("ready", "unreachable"), job["last_error"]
            assert "network unreachable" in job["last_error"] and "127.0.0.1:9" in job["last_error"]
            w = (await workers(records))["drill-a"]
            assert w["status"] == "sleeping" and w["wake_check"] is True
            event = next(e for e in await records.events_for_job(job_id) if e["kind"] == "unreachable")
            assert "127.0.0.1:9" in event["payload"]["message"]

            # A worker that still has its network finishes it.
            await records._exec("UPDATE workers SET status = 'idle' WHERE slug = 'drill-b'")
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert job["status"] == "in_review" and job["worker_slug"] == "drill-b", job["last_error"]
        finally:
            await pool.close()

    asyncio.run(body())


def test_the_tests_panel(city):  # noqa: F811
    csrf = admin_session(city)
    page = city.get("/city/security").text
    assert 'id="tests"' in page and "Crash drills" in page and "None open." in page
    assert "every 15 minutes" in page and "off (no public_url)" in page
    assert "after the next reboot" in page                          # the reboot drill has not run

    r = city.records
    rid = city.call(r.test_start, "drill:kill-job", "drills")
    city.call(r.test_finish, rid, "ok", {"expected": drills.EXPECTED["kill-job"]}, "12:00:00 killed")
    rid2 = city.call(r.test_start, "drill:kill-job", "drills")
    city.call(r.test_finish, rid2, "ok", {}, "12:10:00 killed again")
    city.call(r.findings_sync, "website", [{"key": "header:x-content-type-options", "severity": "medium",
                                            "title": "X-Content-Type-Options missing", "detail": "evidence"}])
    page = city.get("/city/security").text
    assert "X-Content-Type-Options missing" in page and "1 medium" in page
    assert "passed twice in a row" in page
    run_page = city.get(f"/city/security/tests/{rid}").text
    assert "12:00:00 killed" in run_page
    assert city.get("/city/security/tests/999").status_code == 404

    # Run now queues a task for the tester; a second one says it waits already
    resp = city.post("/city/security/test", data={"csrf": csrf, "kind": "health"})
    assert resp.status_code == 303 and resp.headers["location"].endswith("note=test-queued#tests")
    resp = city.post("/city/security/test", data={"csrf": csrf, "kind": "health"})
    assert "note=busy" in resp.headers["location"]
    assert city.post("/city/security/test", data={"csrf": csrf, "kind": "drills", "only": "disk"}).status_code == 303
    tasks = {t["kind"]: t for t in city.call(r.stasks_open)}
    assert tasks["drills"]["options"] == {"only": ["disk"]} and tasks["health"]["requested_by"] == "alice"
    live = city.get("/city/security/tests-live")
    assert live.status_code == 200 and 'hx-get="/city/security/tests-live"' in live.text
    assert city.post("/city/security/test", data={"csrf": csrf, "kind": "rm"}).status_code == 400
    assert city.post("/city/security/test", data={"csrf": "bad", "kind": "health"}).status_code in (400, 403)

    # Pause stops every test; resume lets them run again
    resp = city.post("/city/security/test", data={"csrf": csrf, "action": "pause"})
    assert "note=paused" in resp.headers["location"]
    assert city.call(r.state_get, tester_run.PAUSED_KEY)["by"] == "alice"
    assert "Tests are paused" in city.get("/city/security").text
    city.post("/city/security/test", data={"csrf": csrf, "action": "resume"})
    assert city.call(r.state_get, tester_run.PAUSED_KEY) is None
    city.call(r.state_set, tester_run.DRILLS_OFF_KEY, {"why": "kill-dispatcher did not recover"})
    assert "Crash drills are off" in city.get("/city/security").text
    city.post("/city/security/test", data={"csrf": csrf, "action": "drills-on"})
    assert city.call(r.state_get, tester_run.DRILLS_OFF_KEY) is None

    # The tests panel is for signed-in admins only
    city.post("/city/logout", data={"csrf": csrf})
    assert city.get("/city/security/tests-live").status_code in (303, 401)


def test_phone_push_routes(city, monkeypatch):  # noqa: F811
    from city.web.routes import security

    csrf = admin_session(city)
    key_response = city.get("/city/push/key")
    assert key_response.status_code == 200 and key_response.json()["publicKey"]
    assert city.call(city.records.state_get, "webpush_vapid")["public"] == key_response.json()["publicKey"]
    endpoint = "https://push.invalid/subscription"
    assert city.post("/city/push/subscribe", data={"csrf": csrf,
        "subscription": '{"endpoint":"' + endpoint + '","keys":{"p256dh":"p","auth":"a"}}'}).status_code == 200
    assert city.call(city.records.push_subscriptions)[0]["endpoint"] == endpoint
    calls = []
    async def fake_push(records, title, body, url):
        calls.append((title, url))
    monkeypatch.setattr(security, "send_all", fake_push)
    assert city.post("/city/push/test", data={"csrf": csrf}).status_code == 200
    assert calls == [("Agentopolis test", "/city/security")]
    assert city.post("/city/push/unsubscribe", data={"csrf": csrf, "endpoint": endpoint}).status_code == 200
    assert city.call(city.records.push_subscriptions) == []
    city.post("/city/logout", data={"csrf": csrf})
    assert city.get("/city/push/key").status_code in (303, 401)
    assert city.post("/city/push/subscribe", data={"csrf": csrf,
        "subscription": '{"endpoint":"https://push.invalid/again","keys":{"p256dh":"p","auth":"a"}}'}).status_code in (303, 401)
    assert city.post("/city/push/unsubscribe", data={"csrf": csrf, "endpoint": endpoint}).status_code in (303, 401)


def test_every_route_refuses_a_stranger(city):  # noqa: F811
    """The website check's session test, against the real app and its database."""
    async def check():
        run = TestRun(None, "website", "test")
        transport = httpx.ASGITransport(app=city.app)
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            n = await website.protected_findings(run, client, "https://testserver", "/city", "test")
        return n, run

    n, run = city.portal.call(check)
    assert n > 30, run.lines
    assert run.findings == [], [(f.key, f.detail) for f in run.findings]


class SlowDocker(Phase5Docker):
    """The daemon does not answer the first container create of a job in time."""

    def __init__(self, fake):
        super().__init__(fake)
        self.slow_once = True

    async def create(self, name, spec):
        if spec["Labels"].get("city.role") == "job" and self.slow_once:
            self.slow_once = False
            raise httpx.ReadTimeout("")
        return await super().create(name, spec)

    async def list(self, label, all_=True):
        return []


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_a_docker_timeout_sends_the_job_back_to_ready(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setattr(job_runs, "WATCH_SECONDS", 0.3)
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = SlowDocker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"]) == ("ready", "docker"), job["last_error"]
            assert "the Docker daemon did not answer in time (ReadTimeout)" in job["last_error"]
            event = next(e for e in await records.events_for_job(job_id) if e["kind"] == "requeued")
            assert event["payload"]["reason"] == "docker"
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert job["status"] == "in_review" and job["attempts"] == 1, job["last_error"]
        finally:
            await pool.close()

    asyncio.run(body())
