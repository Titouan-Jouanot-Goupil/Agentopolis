"""Phase 7 against PostgreSQL: the security tables, job claims paused while the
city patches (running jobs hand off with pause_reason patching, never counted
against their cap), and the Security page."""

import asyncio
import subprocess
import time

import pytest

from city.dispatcher import job_runs
from city.dispatcher.service import Dispatcher
from city.security.service import KINDS

from .conftest import needs_pg, open_records
from .test_phase4_pg import admin_session, city  # noqa: F401 - the fixture
from .test_phase5_pg import Phase5Docker, run_jobs, start_city
from .test_phase6_pg import git, setup

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = needs_pg


def vuln(cve, severity="HIGH", fixed="2", package="openssl", installed="1", status="open"):
    return {"package": package, "installed": installed, "fixed_in": fixed, "cve": cve, "severity": severity,
            "kind": "debian", "title": "t", "status": status}


def test_security_records(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            # vulnerabilities: new, still there, gone
            assert await records.vulns_record("image:city-app", [vuln("CVE-1"), vuln("CVE-2", "CRITICAL")]) == \
                {"new": 2, "patched": 0}
            assert await records.vulns_record("vm", [vuln("CVE-9", "LOW", "")]) == {"new": 1, "patched": 0}
            assert await records.vulns_record("image:city-app", [vuln("CVE-2", "CRITICAL"), vuln("CVE-3")]) == \
                {"new": 1, "patched": 1}
            assert await records.vulns_counts() == {"image:city-app": {"CRITICAL": 1, "HIGH": 1}, "vm": {"LOW": 1}}
            rows = await records.vulns_open()
            assert [r["cve"] for r in rows] == ["CVE-2", "CVE-3", "CVE-9"]           # most severe first
            assert [r["cve"] for r in await records.vulns_open(severities=["CRITICAL"])] == ["CVE-2"]
            assert [r["cve"] for r in await records.vulns_patched_recent()] == ["CVE-1"]
            # CVE-1 comes back: it is open again, not a second row
            await records.vulns_record("image:city-app", [vuln("CVE-1"), vuln("CVE-2", "CRITICAL"), vuln("CVE-3")])
            assert len(await records.vulns_open("image:city-app")) == 3
            assert await records.vulns_record("image:city-app", []) == {"new": 0, "patched": 3}
            await records.vulns_record("image:gone", [vuln("CVE-7")])
            assert await records.vulns_forget(["vm", "image:city-app"]) == 1
            assert await records.vulns_counts() == {"vm": {"LOW": 1}}

            # tasks: one of each kind at a time
            t1 = await records.stask_create("scan", "alice")
            assert t1 and await records.stask_create("scan", "bob") is None
            t2 = await records.stask_create("patch", "alice", {"force": True})
            claimed = await records.stask_claim(KINDS)
            assert claimed["id"] == t1 and claimed["status"] == "running"
            assert (await records.stask_claim(KINDS))["options"] == {"force": True}
            await records.stask_finish(t1, True)
            assert await records.stask_create("scan", "bob")                     # the old one is done
            assert await records.stasks_interrupted(KINDS) == 1                # t2 was running
            assert {t["id"]: t["status"] for t in await records.stasks_recent()}[t2] == "failed"

            # claims
            assert await records.claims_paused() is None
            await records.claims_pause("patching", "patch run #3")
            paused = await records.claims_paused()
            assert paused["reason"] == "patching" and paused["by"] == "patch run #3"
            assert await records.claims_resume() and not await records.claims_resume()

            # patch runs, scans, backups, releases
            rid = await records.patch_start("nightly")
            await records.patch_update(rid, [{"image": "city-app", "result": "tested"}], "line 1")
            run = await records.patch_run(rid)
            assert run["result"] is None and run["finished_at"] is None and run["log"] == "line 1"
            await records.patch_update(rid, [{"image": "city-app", "result": "rolled_out"}], "line 1\nline 2", "ok")
            run = await records.patch_run(rid)
            assert run["result"] == "ok" and run["finished_at"] and run["images"][0]["result"] == "rolled_out"
            rid2 = await records.patch_start("admin")
            assert await records.patch_interrupted() == 1
            assert (await records.patch_run(rid2))["result"] == "failed"
            sid = await records.scan_start("nightly")
            await records.scan_finish(sid, "ok", {"vm": {"LOW": 1}}, "done")
            assert (await records.scans_recent(1))[0]["summary"] == {"vm": {"LOW": 1}}
            await records.backup_record("city-1.dump", 1234, True)
            await records.backup_record("", 0, False, "db down")
            assert [b["result"] for b in await records.backups_recent()] == ["failed", "ok"]
            from datetime import UTC, datetime
            at = datetime(2026, 12, 1, tzinfo=UTC)
            await records.release_save("Trivy", "city-security", "0.76.2", "0.77.0", at, at)
            await records.release_save("Trivy", "city-security", "0.76.2", "", None, None, "offline")
            r = (await records.releases())[0]
            assert (r["latest"], r["latest_at"], r["error"]) == ("0.77.0", at, "offline")   # the last answer stays
            await records.state_set("vm_host", {"reboot_required": True})
            assert (await records.state_get("vm_host"))["reboot_required"] is True
        finally:
            await pool.close()

    asyncio.run(body())


def test_the_pool_survives_a_database_restart(pg_dsn):
    """A patch run replacing db closes every connection: the next call must get a
    fresh one, not fail with AdminShutdown."""
    import psycopg

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            await records.state_set("pool_check", {"n": 1})
            async with pool.connection() as conn:
                pids = {(await (await conn.execute("SELECT pg_backend_pid() AS p")).fetchone())["p"]}
            async with await psycopg.AsyncConnection.connect(pg_dsn, autocommit=True) as admin:
                for pid in pids:
                    await admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
            assert (await records.state_get("pool_check"))["n"] == 1
            await records.state_delete("pool_check")
        finally:
            await pool.close()

    asyncio.run(body())


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_patching_pauses_claims_and_running_jobs_hand_off(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setattr(job_runs, "WATCH_SECONDS", 0.3)
    settings, fake, good = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.env = {"alpha": {"FAKE_MODE": "steps", "FAKE_STEP_SECONDS": "1", "FAKE_GOOD": str(good)}}
            job_id = await records.job_create(pid, "Three steps", "Write STEP-1.md, STEP-2.md and STEP-3.md.",
                                              capability="cheap")
            await d.tick()
            task = d.jobs[job_id]
            work = tmp_path / "projects" / "demo" / "work" / str(job_id)
            logs = tmp_path / "projects" / "demo" / "logs" / str(job_id)
            deadline = time.monotonic() + 30
            while "Step 1" not in git(work, "log", "--format=%s") and time.monotonic() < deadline:
                await asyncio.sleep(0.2)

            # A patch run starts: claims pause, the running job finishes its step and hands off.
            await records._exec("UPDATE jobs SET handoff_count = %s WHERE id = %s", (job_runs.MAX_HANDOFFS, job_id))
            await records.claims_pause("patching", "patch run #1")
            await asyncio.wait_for(task, 60)
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"]) == ("ready", "patching"), job["last_error"]
            assert job["handoff_count"] == job_runs.MAX_HANDOFFS + 1      # counted, but never sent to review
            assert job["last_error"] == "alpha handed it off: the city is patching its images"
            assert (logs / "STOP").read_text() == "the city is patching its images\n"
            events = {e["kind"]: e["payload"] for e in await records.events_for_job(job_id)}
            assert events["stop_requested"] == {"city": "patching"}

            # While paused, nothing starts; after, the job runs again.
            await d.tick()
            assert not d.jobs and (await records.job_get(job_id))["status"] == "ready"
            await records.claims_resume()
            docker.env["alpha"]["FAKE_MODE"] = "finish"
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert job["status"] == "in_review" and job["report"]["outcome"] == "changes"
        finally:
            await pool.close()

    asyncio.run(body())


def test_the_security_page(city):  # noqa: F811
    assert city.get("/city/security").status_code == 303           # signed out
    csrf = admin_session(city)
    page = city.get("/city/security").text
    assert '<a href="/city/security" aria-current="page">Security</a>' in page
    assert '<section class="panel security-notifications" id="phone-notifications"' in page
    assert all(f'data-push-{action}' in page for action in ("enable", "disable", "test"))
    assert "Nothing scanned yet" in page and "No patch run yet" in page and "No backup yet" in page
    assert "next night starts at" in page.lower()
    assert "Agentopolis 9.9.9 available" not in page
    city.settings.city_update_repo = "agentopolis/city"
    city.settings.city_update_mode = "auto"
    city.call(city.records.state_set, "city_release", {"name": "Agentopolis", "version": "9.9.9",
             "published_at": "2026-12-01T00:00:00+00:00", "cooldown_ends": "2026-12-08T00:00:00+00:00"})
    page = city.get("/city/security").text
    assert "Agentopolis 9.9.9 available, cool-down ends 2026-12-08" in page
    assert "scheduled for auto-apply after the cool-down" in page
    city.call(city.records.state_set, "city_release", {})
    assert "Agentopolis 9.9.9 available" not in city.get("/city/security").text
    city.call(city.records.state_set, "city_release", {"version": "9.9.9", "cooldown_ends": "2026-12-08T00:00:00+00:00"})
    city.settings.city_update_mode = "notify"
    page = city.get("/city/security").text
    assert "Agentopolis 9.9.9 available, cool-down ends 2026-12-08" in page
    assert "scheduled for auto-apply after the cool-down" not in page

    r = city.records
    city.call(r.vulns_record, "image:city-app", [vuln("CVE-2026-1", "CRITICAL", package="openssl")])
    city.call(r.vulns_record, "vm", [vuln("CVE-2026-2", "LOW", "", package="bash")])
    city.call(r.vulns_record, "image:city-planner", [{**vuln("CVE-2026-3", package="urllib3"),
                                                     "kind": "python-pkg (bundled in pip)", "status": "needs_approval"}])
    sid = city.call(r.scan_start, "nightly")
    city.call(r.scan_finish, sid, "ok", {"vm": {"LOW": 1}, "image:city-app": {"CRITICAL": 1, "fixable": 1}}, "")
    rid = city.call(r.patch_start, "nightly")
    city.call(r.patch_update, rid, [{"image": "city-app", "services": ["web"], "reasons": ["newer base image x"],
                                     "result": "rolled_back", "why": "smoke tests failed"}], "12:00:00 hello", "rolled_back")
    city.call(r.backup_record, "city-20261207-013000.dump", 2_000_000, True)
    city.call(r.state_set, "vm_host", {"kernel": "6.12", "reboot_required": True, "reboot_time": "04:30",
                                        "reboot_packages": ["linux-image"], "unattended_upgrades": "active",
                                        "at": "2026-12-07T01:00:00+00:00"})
    page = city.get("/city/security").text
    assert "1 critical" in page and "CVE-2026-1" in page and "the VM (Debian packages)" in page
    assert "CVE-2026-2" not in page                     # only Critical and High until a component is picked
    assert "waits for pip" in page
    assert "CVE-2026-2" in city.get("/city/security", params={"component": "vm"}).text
    city.call(r.vulns_record, "image:city-planner", [vuln(f"CVE-2027-{i}", "LOW") for i in range(301)])
    many = city.get("/city/security", params={"component": "image:city-planner"}).text
    assert "The 300 most serious are listed, of 301." in many               # a long list says it is cut
    assert f'href="/city/security/runs/{rid}"' in page and "city-app: rolled back" in page
    assert "city-20261207-013000.dump" in page and "1.9 MiB" in page
    assert "reboot pending" in page and "linux-image" in page
    run_page = city.get(f"/city/security/runs/{rid}").text
    assert "smoke tests failed" in run_page and "12:00:00 hello" in run_page
    assert city.get("/city/security/runs/999").status_code == 404

    running_id = city.call(r.patch_start, "nightly")
    city.call(r.patch_update, running_id, [{"image": "city-app", "services": ["web"],
                                            "reasons": ["newer base image"], "result": "building"}],
              "12:01:00 building city-app")
    security = city.get("/city/security").text
    assert f'hx-get="/city/security/live"' in security and 'hx-trigger="every 5s"' in security
    assert f'href="/city/security/runs/{running_id}">Follow patch run #{running_id}</a>' in security
    live_security = city.get("/city/security/live").text
    assert 'id="security-live"' in live_security and 'hx-get="/city/security/live"' in live_security
    assert f'href="/city/security/runs/{running_id}">Follow patch run #{running_id}</a>' in live_security
    live_run_page = city.get(f"/city/security/runs/{running_id}").text
    assert f'hx-get="/city/security/runs/{running_id}"' in live_run_page
    assert 'hx-select="#patch-run-live"' in live_run_page and 'hx-trigger="every 5s"' in live_run_page
    assert "building city-app" in live_run_page and "city-app" in live_run_page and "building" in live_run_page
    city.call(r.patch_update, running_id, [{"image": "city-app", "services": ["web"],
                                            "reasons": ["newer base image"], "result": "testing"}],
              "12:01:00 building city-app\n12:01:05 candidate passed")
    refreshed = city.get(f"/city/security/runs/{running_id}").text
    assert "candidate passed" in refreshed and "testing" in refreshed

    # Scan now queues a task; a second one while it waits says so
    resp = city.post("/city/security/task", data={"csrf": csrf, "kind": "scan"})
    assert resp.status_code == 303 and resp.headers["location"].endswith("note=queued")
    resp = city.post("/city/security/task", data={"csrf": csrf, "kind": "scan"})
    assert resp.headers["location"].endswith("note=busy")
    tasks = city.call(r.stasks_open)
    assert [(t["kind"], t["requested_by"]) for t in tasks] == [("scan", "alice")]
    live = city.get("/city/security").text
    assert 'hx-get="/city/security/live"' in live and "Scan now: <strong>pending</strong>" in live
    assert city.post("/city/security/task", data={"csrf": csrf, "kind": "rollback"}).status_code == 400
    assert city.post("/city/security/task", data={"csrf": csrf, "kind": "rollback", "confirm": "1"}).status_code == 303
    assert city.post("/city/security/task", data={"csrf": csrf, "kind": "patch", "force": "1"}).status_code == 303
    assert city.call(r.stasks_open)[-1]["options"] == {"force": True}
    assert city.post("/city/security/task", data={"csrf": "bad", "kind": "scan"}).status_code in (400, 403)
    assert city.post("/city/security/task", data={"csrf": csrf, "kind": "rm"}).status_code == 400


def test_the_security_page_shows_settings_changes_with_values(city):  # noqa: F811
    """A change entry has a "values" key: Jinja's change.values would be dict.values (the 0.9.22 crash)."""
    admin_session(city)
    city.call(city.records.state_set, "settings_changes", {"entries": [
        {"at": "2026-12-10T20:00:00+00:00", "changed_keys": ["allow_paid_workers", "openai_api_key"], "alert": True,
         "values": {"allow_paid_workers": {"old": False, "new": True},
                    "openai_api_key": {"old": "sk-stored-before-0.9.19", "new": "(hidden)"}}},
        {"at": "2026-12-10T19:00:00+00:00", "changed_keys": ["port"], "alert": False}]})
    r = city.get("/city/security")
    assert r.status_code == 200
    assert "<code>allow_paid_workers</code>: <code>false</code> → <code>true</code>" in r.text
    assert "sk-stored" not in r.text and "(hidden)" in r.text
