"""Phase 5 against PostgreSQL: the Done-when drills with a fake Docker that runs
the real git tasks and the real aider adapter as local processes.

- A quota stop: the worker sleeps until the reset in the message, the job and its
  commit go to the other worker at once, which finishes it.
- A quota with no reset time: back-off, then a test request decides.
- A container killed from outside goes back to ready (an old report does not
  count), and a job killed three times in a row fails.
"""

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from city.config import Settings
from city.dispatcher import service
from city.dispatcher.service import Dispatcher
from city.dispatcher.worker_care import WAKE_CHECK

from .conftest import needs_pg, open_records
from .test_dispatcher import FakeDocker

REPO = Path(__file__).resolve().parents[1]
HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = [needs_pg, pytest.mark.skipif(not HAS_GIT, reason="no git")]

# A fake aider: FAKE_MODE says how the job run goes, FAKE_TEST how a test request goes.
FAKE_AIDER = r"""#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
if "--version" in args:
    print("aider 0.86.2"); sys.exit(0)
if "--message" in args:                                   # a test request
    if os.environ.get("FAKE_TEST") == "quota":
        print("litellm.RateLimitError: RateLimitError: rate limited, no time given"); sys.exit(1)
    print("42"); sys.exit(0)
msg = open(args[args.index("--message-file") + 1]).read()
with open(os.path.join(os.environ["CITY_LOGS"], "prompts.log"), "a") as f:
    f.write(f"--- {os.environ.get('CITY_WORKER')}\n{msg}\n")
mode = os.environ.get("FAKE_MODE", "finish")
def commit(text, message):
    with open("GREETING.md", "a") as f:
        f.write(text)
    subprocess.run(["git", "add", "GREETING.md"], check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], check=True)
if mode == "quota":
    commit("Hello\n", "start the greeting")
    print("litellm.RateLimitError: RateLimitError: GeminiException - Quota exceeded. Please retry in 20m0s.")
    print("The API provider has rate limited you. Try again later or check your quotas.")
    sys.exit(0)                                           # aider may exit 0 after giving up
if mode == "quota_no_time":
    print("litellm.RateLimitError: RateLimitError: rate limited"); sys.exit(1)
if mode == "slow":
    import time; print("working slowly", flush=True); time.sleep(60)
commit("from the city\n", "finish the greeting")
print("Summary: finished GREETING.md")
"""


def worker_file(name: str) -> str:
    return f"""
name = "{name}"
adapter = "aider"
capabilities = ["cheap", "code"]
max_running = 1
enabled = true
[cost]
class = "free"
[model]
name = "openai/fake"
"""


class Phase5Docker(FakeDocker):
    """FakeDocker plus: per-worker environment, test containers (their Cmd), and
    containers 'killed from outside' (exit 137 without running anything)."""

    def __init__(self, fake_aider: Path):
        super().__init__(fake_aider)
        self.env: dict[str, dict] = {}
        self.kill: set[str] = set()
        self.remove_fails = False
        self.remove_hangs: asyncio.Event | None = None   # Docker itself shutting down

    async def remove(self, cid):
        proc = self.procs.get(cid, {}).get("proc")
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        if self.remove_hangs is not None:
            await self.remove_hangs.wait()
            raise RuntimeError("ReadError: the Docker daemon closed the connection")
        if self.remove_fails:
            raise RuntimeError("Cannot send a request, as the client has been closed.")

    async def start(self, cid):
        spec = self.procs[cid]["spec"]
        env = dict(e.split("=", 1) for e in spec["Env"])
        worker = env.get("CITY_WORKER", "")
        if spec["Labels"].get("city.role") == "job" and worker in self.kill:
            self.procs[cid]["killed"] = True
            return
        if spec["Labels"].get("city.role") == "test":
            env.update(PATH=os.environ["PATH"], PYTHONPATH=str(REPO), GIT_CONFIG_GLOBAL="/dev/null",
                       CITY_AIDER_BIN=f"{sys.executable} {self.fake_aider}", HOME=str(self.fake_aider.parent),
                       **self.env.get(worker, {}))
            env["CITY_LOGS"] = str(self.fake_aider.parent / "test-logs")
            self.procs[cid]["proc"] = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "city.adapters", *spec["Cmd"], env=env, cwd=str(self.fake_aider.parent),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            return
        spec["Env"] = spec["Env"] + [f"{k}={v}" for k, v in self.env.get(worker, {}).items()]
        await super().start(cid)

    async def wait(self, cid, timeout=None):
        if self.procs[cid].get("killed"):
            return 137
        return await super().wait(cid, timeout)


def setup(tmp_path, workers: dict[str, str]):
    wdir = tmp_path / "workers"
    wdir.mkdir()
    for slug, name in workers.items():
        (wdir / f"{slug}.toml").write_text(worker_file(name))
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER)
    fake.chmod(0o755)
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(wdir),
                        job_memory_mb=1, memory_reserve_mb=0)
    return settings, fake


async def start_city(records, d, tmp_path):
    pid = await records.project_create("demo", str(tmp_path / "projects" / "demo"), None)
    await records.task_create("init", {"branch": "main"}, pid)
    d.projects_root.mkdir()
    await d.tick()
    await asyncio.gather(*d.git_tasks.values())
    await records.project_set_status(pid, "active")
    return pid


async def run_jobs(d):
    await d.tick()
    jobs = list(d.jobs.values())
    await asyncio.gather(*jobs)
    return len(jobs)


async def run_worker_tasks(d):
    await d.tick()
    await asyncio.gather(*d.worker_tasks.values())


async def workers(records):
    return {w["slug"]: w for w in await records.workers_list()}


async def set_due(records, slug):
    await records._exec("UPDATE workers SET available_at = now() - interval '1 second' WHERE slug = %s", (slug,))


def test_quota_hands_the_job_to_another_worker(pg_dsn, tmp_path):
    settings, fake = setup(tmp_path, {"alpha": "Alpha", "beta": "Beta"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.env = {"alpha": {"FAKE_MODE": "quota"}, "beta": {"FAKE_MODE": "finish"}}
            await records._exec("UPDATE workers SET status = 'disabled' WHERE slug = 'beta'")
            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            before = datetime.now(UTC)
            assert await run_jobs(d) == 1                           # Alpha takes it and hits its quota

            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"], job["handoff_count"], job["attempts"]) == \
                ("ready", "quota", 1, 1), job["last_error"]
            assert "alpha: quota reached: sleeping until" in job["last_error"]
            w = (await workers(records))["alpha"]
            assert w["status"] == "sleeping" and w["quota_hits"] == 1 and w["wake_check"] is False
            assert timedelta(minutes=19) < w["available_at"] - before < timedelta(minutes=21)
            assert w["resets_at"] == w["available_at"] and "the reset time in the error" in w["last_error"]
            hit = next(e for e in await records.events_for_job(job_id) if e["kind"] == "quota_hit")
            assert hit["payload"]["source"] == "error" and "Please retry in 20m0s" in hit["payload"]["message"]
            assert hit["payload"]["commits"] == 1

            # Beta is back: it gets the job at once, with Alpha's commit, and finishes it.
            await records._exec("UPDATE workers SET status = 'idle' WHERE slug = 'beta'")
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert job["status"] == "in_review" and job["worker_slug"] == "beta" and job["attempts"] == 1
            assert job["report"]["outcome"] == "changes" and job["report"]["verified"]["commits"] == 2
            logs = tmp_path / "projects" / "demo" / "logs" / str(job_id)
            assert json.loads((logs / "job.json").read_text())["resumed_from"] == "quota"
            prompts = (logs / "prompts.log").read_text().split("--- ")
            assert "Earlier work on this job" not in prompts[1] and prompts[1].startswith("alpha")
            assert "## Already done by an earlier worker" in prompts[2] and "ran out of quota" in prompts[2]
            work = tmp_path / "projects" / "demo" / "work" / str(job_id)
            assert (work / "GREETING.md").read_text() == "Hello\nfrom the city\n"
            claimed = [e for e in await records.events_for_job(job_id) if e["kind"] == "claimed"]
            assert claimed[0]["payload"] == {"resumes": "quota"}

            # Alpha stays asleep until its reset; at the reset time it wakes without a test.
            await d.tick()
            assert (await workers(records))["alpha"]["status"] == "sleeping"
            await set_due(records, "alpha")
            await d.tick()
            w = (await workers(records))["alpha"]
            assert w["status"] == "idle" and w["last_error"] is None and w["resets_at"] is None
            assert await records.wtask_latest(w["id"], ("test",)) is None
        finally:
            await pool.close()

    asyncio.run(body())


def test_backoff_then_a_test_request_decides(pg_dsn, tmp_path):
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.env = {"alpha": {"FAKE_MODE": "quota_no_time", "FAKE_TEST": "quota"}}
            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            before = datetime.now(UTC)
            await run_jobs(d)
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"], job["handoff_count"]) == ("ready", "quota", 1)
            w = (await workers(records))["alpha"]
            assert w["status"] == "sleeping" and w["wake_check"] is True
            assert timedelta(minutes=14) < w["available_at"] - before < timedelta(minutes=16)

            # Back-off over: a test request first; still over quota, so the next back-off (30 min).
            await set_due(records, "alpha")
            before = datetime.now(UTC)
            await run_worker_tasks(d)
            task = await records.wtask_latest(w["id"], ("test",))
            assert task["requested_by"] == WAKE_CHECK and task["status"] == "failed"
            w = (await workers(records))["alpha"]
            assert w["status"] == "sleeping" and w["quota_hits"] == 2 and w["wake_check"] is True
            assert timedelta(minutes=29) < w["available_at"] - before < timedelta(minutes=31)
            assert (await records.job_get(job_id))["status"] == "ready"      # no job spent on the check

            # The next check passes: awake, the back-off starts over, and the job runs.
            docker.env["alpha"].update(FAKE_TEST="ok", FAKE_MODE="finish")
            await set_due(records, "alpha")
            await run_worker_tasks(d)
            w = (await workers(records))["alpha"]
            assert (w["status"], w["quota_hits"], w["wake_check"]) == ("idle", 0, False)
            await run_jobs(d)
            job = await records.job_get(job_id)
            assert job["status"] == "in_review" and job["handoff_count"] == 1
            kinds = [e["kind"] for e in await records.events_for_job(job_id)][::-1]
            assert kinds == ["created", "claimed", "started", "quota_hit", "claimed", "started", "report"]
        finally:
            await pool.close()

    asyncio.run(body())


def test_a_killed_container_goes_back_to_ready(pg_dsn, tmp_path):
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.kill = {"alpha"}
            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            await run_jobs(d)
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"], job["interruptions"], job["attempts"]) == \
                ("ready", "killed", 1, 1)
            assert "stopped from outside (exit 137)" in job["last_error"]
            assert (await workers(records))["alpha"]["status"] == "idle"

            # A report left by an earlier run must not pass for this one's.
            logs = tmp_path / "projects" / "demo" / "logs" / str(job_id)
            (logs / "report.json").write_text(json.dumps({"outcome": "changes", "summary": "old"}))
            await run_jobs(d)
            job = await records.job_get(job_id)
            assert (job["status"], job["interruptions"]) == ("ready", 2) and not (logs / "report.json").exists()

            # A third kill in a row: failed, not an endless loop. Retry starts the count again.
            await run_jobs(d)
            job = await records.job_get(job_id)
            assert job["status"] == "failed" and "3 times in a row" in job["last_error"]
            assert job["interruptions"] == 0 and job["pause_reason"] is None
            assert await records.job_retry(job_id)
            docker.kill = set()
            await run_jobs(d)
            job = await records.job_get(job_id)
            assert job["status"] == "in_review" and job["attempts"] == 2, job["last_error"]
            kinds = [e["kind"] for e in await records.events_for_job(job_id)][::-1]
            assert kinds.count("requeued") == 2 and kinds.count("failed") == 1
        finally:
            await pool.close()

    asyncio.run(body())


def test_sleeping_worker_keeps_sleeping_across_file_reloads_and_restarts(pg_dsn, tmp_path):
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        d = Dispatcher(settings, records, Phase5Docker(fake))
        try:
            await d.sync_workers(force=True)
            w = (await workers(records))["alpha"]
            until = datetime.now(UTC) + timedelta(hours=2)
            await records.worker_sleep(w["id"], until, False, "quota reached")
            (tmp_path / "workers" / "alpha.toml").write_text(worker_file("Alpha renamed"))
            os.utime(tmp_path / "workers" / "alpha.toml", (1, 1))
            d2 = Dispatcher(settings, records, Phase5Docker(fake))        # a restart
            await d2.recover()
            await d2.tick()
            w = (await workers(records))["alpha"]
            assert w["name"] == "Alpha renamed" and w["status"] == "sleeping" and w["available_at"] == until
            # Disabled meanwhile: it stays disabled, its quota still counts.
            await records._exec("UPDATE workers SET status = 'disabled', last_error = NULL WHERE id = %s", (w["id"],))
            await records.worker_sleep(w["id"], until, False, "quota reached")
            w = (await workers(records))["alpha"]
            assert w["status"] == "disabled" and w["last_error"] is None and w["quota_hits"] == 2
        finally:
            await pool.close()

    asyncio.run(body())


def test_a_stop_mid_job_never_fails_the_job(pg_dsn, tmp_path):
    """docker compose restart dispatcher (or a reboot) while a job runs: the job stays
    claimed, even when removing its container fails during the stop, and the next
    start returns it to ready. It used to be marked failed ("dispatcher error")."""
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.env = {"alpha": {"FAKE_MODE": "slow"}}
            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            stop = asyncio.Event()
            runner = asyncio.create_task(d.run(stop))
            for _ in range(200):
                if any(p.get("proc") and p["spec"]["Labels"].get("city.role") == "job" for p in docker.procs.values()):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.5)
            docker.remove_fails = True
            stop.set()
            await asyncio.wait_for(runner, 15)
            job = await records.job_get(job_id)
            assert job["status"] == "claimed" and job["last_error"] is None
            docker.remove_fails = False
            await Dispatcher(settings, records, docker).recover()
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"]) == ("ready", "reboot")
        finally:
            await pool.close()

    asyncio.run(body())


def test_a_stop_that_outlasts_the_database_ends_quietly(pg_dsn, tmp_path, monkeypatch):
    """A VM reboot stops Docker too: removing the job's container hung past
    SHUTDOWN_SECONDS, `city dispatcher` closed the database pool, and the job's own
    cleanup then queried it ("Task exception was never retrieved ... PoolClosed").
    A stop's cleanup leaves the database alone; the job stays claimed for recover()."""
    monkeypatch.setattr(service, "SHUTDOWN_SECONDS", 0.5)
    settings, fake = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.env = {"alpha": {"FAKE_MODE": "slow"}}
            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            stop = asyncio.Event()
            runner = asyncio.create_task(d.run(stop))
            for _ in range(200):
                if any(p.get("proc") and p["spec"]["Labels"].get("city.role") == "job" for p in docker.procs.values()):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.5)
            task = d.jobs[job_id]
            release = asyncio.Event()
            docker.remove_hangs = release
            stop.set()
            await asyncio.wait_for(runner, 15)
            assert not task.done()                      # still removing its container
        finally:
            await pool.close()                          # what `city dispatcher` does next
        release.set()
        await asyncio.wait([task], timeout=10)
        assert task.done() and task.exception() is None

        records, pool = await open_records(pg_dsn)
        try:
            job = await records.job_get(job_id)
            assert job["status"] == "claimed" and job["last_error"] is None
        finally:
            await pool.close()

    asyncio.run(body())
