"""Crash drills: one fault at a time, each with its expected outcome.

| Drill           | Fault                                         | Expected outcome                                  |
| kill-job        | docker kill of a running job's container      | back to ready; the other worker finishes it       |
| kill-dispatcher | its process killed inside its container       | Docker restarts it within a minute; the job runs  |
|                 |                                               | on, never twice                                   |
| restart-db      | docker restart of the database                | web and dispatcher reconnect; the job finishes    |
| memory          | a job allocates past its memory cap           | only that container stops; back to ready          |
| quota           | a fake quota error                            | the worker sleeps until its reset; the other      |
|                 |                                               | worker finishes the job                           |
| offline         | a running job's container cut off its network | the run stops cleanly; back to ready; the other   |
|                 |                                               | worker finishes it                                |
| github          | the reporter's pushes refused                 | reports queue locally, go out once it is back     |
| disk            | the tester's small volume filled to 95%       | a finding on the Security page and a report       |
| reboot          | (manual: sudo reboot)                         | checked after every boot: everything is back,     |
|                 |                                               | shutdown and boot reports pushed                  |

The drill jobs run in the `drills` project on two drill workers (drill-a,
drill-b: the drill adapter, no model, free), whose files the tester writes.
Job claims are held for anything else meanwhile. If the city has not
recovered 10 minutes after a fault, the drills stop, an incident report goes
out, and drills stay off until an admin turns them back on.
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from city.security import report
from city.tester import health
from city.tester.run import (DRILLS_OFF_KEY, WEB, TestRun, city_busy, services_state, sync_findings, unhealthy,
                             wait_healthy)
from city.workers.files import save_worker_file

DRILLS = ("kill-job", "kill-dispatcher", "restart-db", "memory", "quota", "offline", "github", "disk",
          "secrets")
EXPECTED = {
    "kill-job": "back to ready; the other worker finishes it from the commits",
    "kill-dispatcher": "Docker restarts it within a minute; no job lost or run twice",
    "restart-db": "web and dispatcher reconnect; no job lost",
    "memory": "only that container stops; the job returns to ready and finishes",
    "quota": "the worker sleeps until its reset; the job moves to the other worker",
    "offline": "the run stops cleanly; the job returns to ready; the other worker finishes it",
    "github": "reports queue locally and go out once GitHub is back",
    "disk": "a disk finding on the Security page and in a status report",
    "secrets": "no secret-like path is readable in a worker, preview or planner review run",
    "reboot": "everything returns by itself; shutdown and boot reports pushed",
}
PROJECT = "drills"
WORKERS = ("drill-a", "drill-b")
RECOVERY = 600                 # seconds the city has to recover after a fault
JOB_WAIT = 600                 # seconds running jobs get to finish before the drills
DRILL_VOLUME = Path(os.environ.get("CITY_DRILL_VOLUME", "/drill-volume"))
FILL = DRILL_VOLUME / "fill"
KILL_DISPATCHER = """
import os, signal
me = os.getpid()
for p in os.listdir('/proc'):
    if not p.isdigit() or int(p) in (1, me):
        continue
    try:
        argv = open(f'/proc/{p}/cmdline', 'rb').read().split(b'\\0')
    except OSError:
        continue
    if b'dispatcher' in argv[-2:] and any(a.endswith(b'/city') or a == b'city' for a in argv):
        print('killing', p, flush=True)
        os.kill(int(p), signal.SIGKILL)
"""
WORKER_FILE = """# Managed by the tester: a worker for its crash drills (the drill adapter: no
# model, a few committed files, a fault on request). Rewritten at each drill
# run; edits here are lost. Free.
name         = "Drill worker {letter}"
adapter      = "drill"
capabilities = ["drill"]
max_running  = {max_running}
enabled      = {enabled}
network      = "models"            # a drill cuts it

[cost]
class = "free"
note  = "No model: commits a few files for the tester's crash drills"

[limits]
reset       = "backoff"
job_minutes = 15
"""


class DrillFailed(Exception):
    pass


class Drills:
    def __init__(self, svc, run: TestRun):
        self.svc, self.run = svc, run
        self.records, self.docker, self.settings = svc.records, svc.docker, svc.settings
        self.log = run.log
        self.project_id: int | None = None
        self.worker_ids: dict[str, int] = {}

    # ---------- setup ----------

    async def setup(self) -> None:
        project = await self.records.project_by_name(PROJECT)
        if project is None:
            pid = await self.records.project_create(PROJECT, f"{self.settings.projects_dir}/{PROJECT}", None,
                                                    status="active", requested_by="tester")
            await self.records.task_create("init", {"branch": "main"}, pid)
            self.log(f"project {PROJECT} created")
        deadline = time.monotonic() + 120
        while True:
            project = await self.records.project_by_name(PROJECT)
            if project and project["repo_state"] == "ready":
                break
            if time.monotonic() > deadline:
                raise DrillFailed(f"the {PROJECT} project's repository is not ready")
            await asyncio.sleep(2)
        if project["status"] != "active":
            await self.records.project_set_status(project["id"], "active")
        self.project_id = project["id"]
        for slug in WORKERS:
            await self.set_worker(slug, enabled=True, max_running=1)
        await self.wake_workers()

    async def wake_workers(self) -> None:
        """The drill workers are the tester's own: one left asleep by an earlier
        drill (a fake quota, a cut network) takes jobs again at once."""
        for slug, worker_id in self.worker_ids.items():
            if await self.records.worker_wake(worker_id, True):
                self.log(f"{slug} was asleep from an earlier drill: woken")

    async def teardown(self) -> None:
        for slug in WORKERS:
            try:
                await self.set_worker(slug, enabled=False, max_running=1, wait=False)
            except Exception as exc:  # noqa: BLE001
                self.log(f"could not disable {slug}: {exc}")

    async def set_worker(self, slug: str, *, enabled: bool, max_running: int, wait: bool = True) -> None:
        text = WORKER_FILE.format(letter=slug[-1].upper(), enabled=str(enabled).lower(), max_running=max_running)
        await asyncio.to_thread(save_worker_file, self.settings.workers_dir, slug, text)
        await self.records.notify("workers")
        if not wait:
            return
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            w = next((w for w in await self.records.workers_list() if w["slug"] == slug), None)
            if w and w["max_running"] == max_running and (w["status"] == "disabled") == (not enabled) \
                    and w["status"] != "error":
                self.worker_ids[slug] = w["id"]
                return
            await asyncio.sleep(1)
        raise DrillFailed(f"the dispatcher did not pick up {slug}'s file within 60 s")

    def slug_of(self, worker_id: int | None) -> str:
        return next((s for s, i in self.worker_ids.items() if i == worker_id), f"worker #{worker_id}")

    # ---------- jobs ----------

    async def new_job(self, title: str, **settings) -> int:
        goal = "\n".join(f"{k}: {v}" for k, v in settings.items())
        goal += "\n\nA crash drill job of the tester: the drill adapter commits DRILL-1.md, DRILL-2.md, ..."
        job_id = await self.records.job_create(self.project_id, f"drill: {title}", goal, capability="drill",
                                               done_criteria="Every DRILL-n.md is committed once.", priority=100)
        self.log(f"job #{job_id} created ({', '.join(f'{k} {v}' for k, v in settings.items())})")
        return job_id

    async def job(self, job_id: int) -> dict | None:
        try:
            return await self.records.job_get(job_id)
        except Exception as exc:  # noqa: BLE001 - the database restarts in one drill
            self.log(f"(database: {type(exc).__name__})")
            return None

    async def wait_job(self, job_id: int, cond, timeout: float, what: str) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            j = await self.job(job_id)
            if j and cond(j):
                return j
            await asyncio.sleep(1)
        j = await self.job(job_id)
        raise DrillFailed(f"{what}: not within {timeout:.0f} s (job #{job_id} is "
                          f"{(j or {}).get('status')}, {(j or {}).get('last_error') or 'no error'})")

    async def wait_step(self, job_id: int, step: int, timeout: float = 240) -> dict:
        return await self.wait_job(
            job_id, lambda j: j["status"] == "claimed" and j.get("container_id")
            and f"step {step}: committed" in (j.get("log_tail") or ""), timeout, f"step {step} committed")

    async def wait_event(self, job_id: int, kind: str, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                events = await self.records.events_for_job(job_id)
            except Exception:  # noqa: BLE001
                events = []
            hit = next((e for e in events if e["kind"] == kind), None)
            if hit:
                return hit
            await asyncio.sleep(1)
        raise DrillFailed(f"no {kind!r} event for job #{job_id} within {timeout:.0f} s")

    async def finish(self, job_id: int, steps: int, markers: int = 0) -> dict:
        j = await self.wait_job(job_id, lambda j: j["status"] in ("in_review", "failed", "cancelled", "accepted"),
                                RECOVERY, "the job finished")
        report_ = j.get("report") or {}
        if j["status"] != "in_review" or report_.get("outcome") not in ("changes", "no_changes"):
            raise DrillFailed(f"job #{job_id} ended {j['status']} ({report_.get('outcome')}): {j.get('last_error')}")
        verified = report_.get("verified") or {}
        files = {f["path"] for f in verified.get("files") or []}
        wanted = {f"DRILL-{i}.md" for i in range(1, steps + 1)}
        if not wanted <= files:
            raise DrillFailed(f"job #{job_id}: missing {sorted(wanted - files)}")
        commits = verified.get("commits") or 0
        if not steps + markers <= commits <= steps + markers + 2:
            raise DrillFailed(f"job #{job_id}: {commits} commits for {steps} steps and {markers} fault marker(s):"
                              " a step ran twice")
        await self.records.job_accept(job_id, "tester")
        self.log(f"job #{job_id} finished by {self.slug_of(j['worker_id'])}: {commits} commits, accepted")
        return j

    async def sample(self, job_id: int, stop: asyncio.Event) -> int:
        """The most containers of this job running at once (2 would be a job run twice)."""
        most = 0
        while not stop.is_set():
            try:
                running = await self.docker.list(f"city.job={job_id}", all_=False)
                most = max(most, len(running))
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(1)
        return most

    # ---------- the drills ----------

    async def kill_job(self) -> dict:
        job_id = await self.new_job("kill a running job container", steps=4, step_seconds=8)
        j = await self.wait_step(job_id, 1)
        victim = self.slug_of(j["worker_id"])
        await self.set_worker(victim, enabled=True, max_running=0)      # the other worker takes it over
        try:
            started = time.monotonic()
            await self.docker.kill(j["container_id"])
            self.log(f"killed the container of job #{job_id} ({victim})")
            await self.wait_event(job_id, "requeued", 120)
            requeued = time.monotonic() - started
            self.log(f"job #{job_id} back to ready after {requeued:.0f} s")
            done = await self.finish(job_id, 4)
        finally:
            await self.set_worker(victim, enabled=True, max_running=1)
        if done["worker_id"] == self.worker_ids[victim]:
            raise DrillFailed("the killed worker finished the job itself")
        return {"requeued_s": round(requeued), "finished_by": self.slug_of(done["worker_id"])}

    async def kill_dispatcher(self) -> dict:
        job_id = await self.new_job("kill the dispatcher", steps=4, step_seconds=8)
        await self.wait_step(job_id, 1)
        before = (await services_state(self.docker)).get("dispatcher") or {}
        stop = asyncio.Event()
        sampler = asyncio.create_task(self.sample(job_id, stop))
        try:
            started = time.monotonic()
            try:
                _, out, _ = await self.docker.exec_run(before["id"], ["python", "-c", KILL_DISPATCHER], timeout=30)
            except Exception as exc:  # noqa: BLE001 - the exec dies with the container
                out = f"({type(exc).__name__})"
            self.log(f"dispatcher process killed {out.strip()[:200]}")
            back = None
            while time.monotonic() - started < 60:
                now = (await services_state(self.docker)).get("dispatcher") or {}
                if now.get("status") == "running" and (now.get("restarts", 0) > before.get("restarts", 0)
                                                       or now.get("started") != before.get("started")):
                    back = time.monotonic() - started
                    break
                await asyncio.sleep(1)
            if back is None:
                raise DrillFailed("Docker did not restart the dispatcher within a minute (does it run with "
                                  "init: true? a process killed as PID 1 cannot be told from a stop)")
            self.log(f"Docker restarted the dispatcher after {back:.0f} s")
            ok, bad = await wait_healthy(self.docker, 180, ("dispatcher",))
            if not ok:
                raise DrillFailed("the dispatcher did not turn healthy: " + "; ".join(bad))
            done = await self.finish(job_id, 4)
        finally:
            stop.set()
            most = await sampler
        if most > 1:
            raise DrillFailed(f"job #{job_id} ran in {most} containers at once")
        if done["attempts"] != 1:
            raise DrillFailed(f"job #{job_id} took {done['attempts']} attempts: it was run again from scratch")
        return {"restarted_s": round(back), "most_containers": most}

    async def restart_db(self) -> dict:
        job_id = await self.new_job("restart the database", steps=5, step_seconds=8)
        await self.wait_step(job_id, 1)
        db = (await services_state(self.docker))["db"]
        started = time.monotonic()
        self.log("restarting the database")
        await self.docker.restart(db["id"])
        ok, bad = await wait_healthy(self.docker, RECOVERY, ("db", "web", "dispatcher"))
        if not ok:
            raise DrillFailed("not healthy after the restart: " + "; ".join(bad))
        healthy = time.monotonic() - started
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(WEB + "/health")
        if r.status_code != 200:
            raise DrillFailed(f"the website's health check answers {r.status_code}: {r.text[:200]}")
        self.log(f"db, web and dispatcher healthy {healthy:.0f} s after the restart; the website answers")
        await self.finish(job_id, 5)
        return {"healthy_s": round(healthy)}

    async def memory(self) -> dict:
        before = await services_state(self.docker)
        job_id = await self.new_job("push a job container past its memory cap", steps=3, step_seconds=3,
                                    fault="memory")
        ev = await self.wait_event(job_id, "requeued", 300)
        if (ev.get("payload") or {}).get("reason") != "oom":
            raise DrillFailed(f"job #{job_id} was requeued, but not for its memory cap: {ev.get('payload')}")
        self.log(f"job #{job_id}: its container hit the memory cap and the job went back to ready")
        after = await services_state(self.docker)
        moved = [s for s in before if s in after and (after[s]["started"] != before[s]["started"]
                                                     or after[s]["restarts"] != before[s]["restarts"])]
        if moved:
            raise DrillFailed(f"other containers stopped too: {', '.join(moved)}")
        await self.finish(job_id, 3, markers=1)
        return {"others_untouched": len(before)}

    async def quota(self) -> dict:
        job_id = await self.new_job("fake a quota error", steps=3, step_seconds=3, fault="quota")
        ev = await self.wait_event(job_id, "quota_hit", 300)
        victim_id = ev["worker_id"]
        w = await self.records.worker_get(victim_id)
        left = (w["available_at"] - datetime.now(UTC)).total_seconds() if w else 0
        if not w or w["status"] != "sleeping" or not 30 <= left <= 180:
            raise DrillFailed(f"{self.slug_of(victim_id)} is {w and w['status']}, {left:.0f} s before it wakes;"
                              " expected sleeping until its reset in about 2 minutes")
        self.log(f"{self.slug_of(victim_id)} sleeps until its reset ({left:.0f} s)")
        done = await self.finish(job_id, 3, markers=1)
        if done["worker_id"] == victim_id:
            raise DrillFailed("the sleeping worker finished the job itself")
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            w = await self.records.worker_get(victim_id)
            if w and w["status"] in ("idle", "working"):
                break
            await asyncio.sleep(3)
        else:
            raise DrillFailed(f"{self.slug_of(victim_id)} did not wake after its reset")
        self.log(f"{self.slug_of(victim_id)} woke up after its reset")
        return {"finished_by": self.slug_of(done["worker_id"]), "slept_s": round(left)}

    async def offline(self) -> dict:
        job_id = await self.new_job("cut a worker's network", steps=4, step_seconds=8, check_network="yes")
        j = await self.wait_step(job_id, 1)
        victim_id = j["worker_id"]
        network = f"{self.settings.compose_project}_models"
        await self.docker.network_disconnect(network, j["container_id"])
        started = time.monotonic()
        self.log(f"job #{job_id}'s container cut off {network} ({self.slug_of(victim_id)})")
        await self.wait_event(job_id, "unreachable", 180)
        stopped = time.monotonic() - started
        self.log(f"the run stopped {stopped:.0f} s later: network unreachable, the job went back to ready")
        done = await self.finish(job_id, 4)
        if done["worker_id"] == victim_id:
            raise DrillFailed("the worker without a network finished the job itself")
        await self.wake_workers()               # the victim's back-off is not the next drill's business
        return {"stopped_s": round(stopped), "finished_by": self.slug_of(done["worker_id"])}

    async def github(self) -> dict | None:
        if not report.REQUESTS.is_dir():
            self.log("no status reporter here: skipped")
            return None
        res = await report.wait_result(report.request("drill-github", "block", sender="tester",
                                                      extra={"seconds": 300}), 90)
        if not res or not res.get("pushed"):
            raise DrillFailed(f"the reporter did not block GitHub: {res}")
        try:
            queued = await report.wait_result(report.request(
                "drill", "Crash drill: GitHub is blocked. This report must wait in the local queue.",
                sender="tester"), 120)
            if not queued or queued.get("pushed") or not queued.get("queued"):
                raise DrillFailed(f"the report did not queue while GitHub was blocked: {queued}")
            self.log(f"GitHub blocked: the report queued locally ({queued.get('queued')} waiting)")
        finally:
            await report.wait_result(report.request("drill-github", "unblock", sender="tester",
                                                    extra={"seconds": 0}), 90)
        back = await report.wait_result(report.request(
            "drill", "Crash drill: GitHub is back. The queued report goes out with this one.", sender="tester"), 180)
        if not back or not back.get("pushed") or back.get("queued"):
            raise DrillFailed(f"the queued reports did not go out once GitHub was back: {back}")
        self.log("GitHub back: the queued report and this one were pushed")
        return {"queued": queued.get("queued"), "pushed_after": True}

    async def disk(self) -> dict:
        st = os.statvfs(DRILL_VOLUME)
        total = st.f_blocks * st.f_frsize
        if not total:
            raise DrillFailed(f"no test volume at {DRILL_VOLUME}")
        free_now = st.f_bavail * st.f_frsize
        size = max(0, int(total * 0.95) - (total - free_now))
        await asyncio.to_thread(self._fill, size)
        try:
            pct = 100 * (total - os.statvfs(DRILL_VOLUME).f_bavail * st.f_frsize) / total
            self.log(f"test volume {DRILL_VOLUME} filled to {pct:.0f}%")
            check = TestRun(self.records, "health", "drill: disk")
            await check.start()
            await health.check(self.svc, check, ports=())
            res = await sync_findings(self.records, "health", check.findings, log=check.log, wait=180)
            await check.finish()
            key = f"disk:{DRILL_VOLUME}"
            found = next((f for f in await self.records.findings_list() if f["source"] == "health"
                          and f["key"] == key), None)
            if not found:
                raise DrillFailed("no disk finding for the full volume")
            pushed = res.get("report")
            if found["reported_at"] is None:
                raise DrillFailed("the disk finding was not announced in a status report")
            if report.REQUESTS.is_dir() and not (pushed and pushed[0]):
                raise DrillFailed(f"the status report with the disk finding was not pushed: {pushed}")
            self.log(f"finding: {found['title']} ({found['severity']}); status report pushed")
        finally:
            FILL.unlink(missing_ok=True)
        check = TestRun(self.records, "health", "drill: disk, after")
        await check.start()
        await health.check(self.svc, check, ports=())
        await sync_findings(self.records, "health", check.findings, log=check.log)
        await check.finish()
        still = [f for f in await self.records.findings_list() if f["source"] == "health" and f["key"] == key]
        if still:
            raise DrillFailed("the disk finding stayed open after the volume was emptied")
        self.log("volume emptied: the finding is resolved")
        return {"filled_pct": round(pct), "severity": found["severity"]}

    def _fill(self, size: int) -> None:
        chunk = b"\0" * (1 << 20)
        with FILL.open("wb") as f:
            while size > 0:
                f.write(chunk[:min(size, len(chunk))])
                size -= len(chunk)


async def run_drills(svc, run: TestRun, names: list[str] | None = None) -> str:
    """The weekly drills (or the named ones). Returns ok, failed or skipped."""
    names = [n for n in (names or DRILLS) if n in DRILLS]
    off = await svc.records.state_get(DRILLS_OFF_KEY)
    if off:
        run.log(f"drills are off since a failed recovery ({off.get('why')}): turn them on on the Security page")
        run.summary["skipped"] = "drills off"
        return "skipped"
    busy = await city_busy(svc.records)
    city = await svc.records.city_paused()
    if city:
        busy = f"the city is paused by {city.get('by')}: the drills' jobs could not start"
    if busy:
        run.log(f"not now: {busy}")
        run.summary["skipped"] = busy
        return "skipped"
    bad = unhealthy(await services_state(svc.docker))
    if bad:
        run.log("the city is not healthy before the drills: " + "; ".join(bad))
        run.summary["skipped"] = "not healthy"
        return "skipped"
    pre = report.request("drill", "Crash drills start now, one fault at a time: " + ", ".join(names)
                         + ". The website is down for about 30 s while the database restarts; jobs other than"
                           " the drills' wait meanwhile.",
                         "Nothing to roll back: each drill checks the city recovers by itself. If it has not"
                         " recovered 10 minutes after a fault, the drills stop and an incident report follows.",
                         sender="tester")
    pushed, why = await report.wait_pushed(pre, 120)
    run.log(f"pre-flight report: {'pushed' if pushed else why}")
    drills = Drills(svc, run)
    results: dict[str, str] = {}
    await svc.records.claims_pause("testing", f"crash drills (test run #{run.run_id})")
    try:
        deadline = time.monotonic() + JOB_WAIT
        while (others := [j for j in await svc.records.jobs_claimed() if j["capability"] != "drill"]) \
                and time.monotonic() < deadline:
            await asyncio.sleep(5)
        if others:
            run.log(f"{len(others)} job(s) still running: going on")
        await drills.setup()
        for name in names:
            if name == "secrets":
                result = await run_secrets(svc, run)
            else:
                result = await run_one(svc, drills, run, name)
            results[name] = result
            run.summary["drills"] = results
            await run.flush(force=True)
            if result == "unrecovered":
                break
    finally:
        await drills.teardown()
        paused = await svc.records.claims_paused()
        if paused and paused.get("reason") == "testing":
            await svc.records.claims_resume()
    failed = [n for n, r in results.items() if r != "ok"]
    report.request("drill", "Crash drills done: " + ", ".join(f"{n} {r}" for n, r in results.items()) + ".",
                   sender="tester")
    return "failed" if failed else "ok"


async def run_secrets(svc, parent: TestRun) -> str:
    from city.tester.secret_drill import probe

    run = TestRun(svc.records, "drill:secrets", parent.trigger)
    await run.start()
    run.summary["expected"] = EXPECTED["secrets"]
    parent.log(f"drill secrets: {EXPECTED['secrets']}")
    try:
        await probe(svc, run)
        result = "findings" if run.findings else "ok"
    except Exception as exc:  # noqa: BLE001 - a failed probe is a failed drill
        run.log(f"secrets probe failed: {type(exc).__name__}: {exc}")
        run.summary["error"] = f"{type(exc).__name__}: {exc}"
        result = "failed"
    await run.finish(result)
    parent.summary.setdefault("drills", {})["secrets"] = result
    parent.log(f"drill secrets: {result}")
    return result


async def run_one(svc, drills: Drills, parent: TestRun, name: str) -> str:
    run = TestRun(svc.records, f"drill:{name}", parent.trigger)
    await run.start()
    run.summary["expected"] = EXPECTED[name]
    drills.run, drills.log = run, run.log
    parent.log(f"drill {name}: {EXPECTED[name]}")
    started = time.monotonic()
    result = "failed"
    try:
        out = await getattr(drills, name.replace("-", "_"))()
        if out is None:
            result = "skipped"
        else:
            run.summary.update(out)
            result = "ok"
    except DrillFailed as exc:
        run.log(f"FAILED: {exc}")
        run.summary["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001 - recorded, then the recovery check
        run.log(f"error: {type(exc).__name__}: {exc}")
        run.summary["error"] = f"{type(exc).__name__}: {exc}"
    if result == "failed":
        for j in await svc.records.job_list(project_id=drills.project_id, limit=20):
            if j["status"] in ("ready", "retry", "claimed", "in_review", "failed"):
                await svc.records.job_cancel(j["id"])
    ok, bad = await wait_healthy(svc.docker, RECOVERY, log=run.log)
    run.summary["seconds"] = round(time.monotonic() - started)
    if not ok:
        why = f"drill {name}: not recovered after {RECOVERY // 60} minutes: " + "; ".join(bad)
        run.log(why)
        await svc.records.state_set(DRILLS_OFF_KEY, {"why": why[:500], "drill": name})
        report.request("incident", f"The crash drill {name} left the city unhealthy: " + "; ".join(bad)
                       + ". The drills stopped and stay off until an admin turns them back on (Security page).",
                       "Look at the services named above: docker compose ps, docker compose logs <service>.",
                       sender="tester")
        await run.finish("failed")
        parent.log(f"drill {name}: NOT RECOVERED: drills stopped and turned off")
        return "unrecovered"
    await run.finish(result)
    parent.log(f"drill {name}: {result}" + (f" ({run.summary.get('error')})" if result == "failed" else ""))
    return result
