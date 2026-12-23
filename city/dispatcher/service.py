"""The dispatcher: reads worker files, claims jobs, and runs one container per job.

    loop:
      reload worker files that changed (at once on NOTIFY 'workers')
      return jobs with expired leases to ready
      wake sleeping workers whose quota reset has come (after back-off: a test request first)
      run the git tasks the website asked for (check, clone, init)
      run the worker tasks the website asked for (test, login, logout)
      for each idle or working worker with free slots:
          if free memory < job cap + reserve: wait
          claim the next ready job matching its capabilities (SKIP LOCKED)
          if a job: prepare its workspace, start a container from the worker's image
      wait for NOTIFY city_dispatch, or 5 seconds

When a run ends:
- a report: in review; a report with outcome "quota": the worker sleeps until its
  reset (city.dispatcher.quota) and the job, its work committed, goes back to
  ready for any worker with one more handoff;
- a report with outcome "handoff" (the run used 85% of its budget, or its worker
  was disabled, removed or locked meanwhile and the STOP file asked it to finish
  its step): back to ready with one more handoff and the same attempt. Handed off
  more than MAX_HANDOFFS times (quota or not), the job waits in review instead,
  for the planner to split it;
- a report with outcome "unreachable" (the worker lost its network): the worker
  sleeps UNREACHABLE_SLEEP, then a test request decides; the job, its work
  committed, goes back to ready for any worker (never counted against its cap);
- killed from outside (exit 137 or 143, no report), or stopped by its memory
  cap (only that container stops): back to ready, the same workspace, unless
  it was the third time in a row;
- a time limit or any other exit without a report: failed.
While the tester holds the queue (claims paused for "testing": an attack scan
or the crash drills), only drill jobs start; running jobs go on. While an admin
pauses the whole city (City page), no job and no preview build starts.

Every 2 seconds the live sampler (city.dispatcher.live) saves the services'
and job containers' state and traffic for the City page. Previews
(city.dispatcher.previews) build a job's version of a site; each build counts
toward max_running. The City page's Restart button is a 'restart' task in the
shared queue, taken here (this process holds the Docker socket).
After a restart, recover() removes leftover containers and returns claimed jobs
to ready.

The class is made of parts, one file each: this one (the loop, the claims, one job's run),
planner_runs.py (reviews, audits, issue runs, the release), git_runs.py (git, previews,
restarts), worker_care.py (test, login, waking up), upkeep.py (what goes, the daily ideas,
credential checks) and watchers.py (settings, notes, live numbers).

Git work runs in short-lived containers (city.projects.gittask), never in this
process, which holds the Docker socket. Files written by jobs are read with
O_NOFOLLOW and a size cap.

0.9.6: a project's dependencies are installed once per lockfile (city.dispatcher.deps)
and mounted read-only into job containers and builds. A job that reaches review
with commits gets a build check (its preview). A 'push' git task builds a branch,
then pushes it and opens a pull request. Every minute, when jobs wait in review,
the dispatcher may start an automatic review: a headless planner run
(city.planner review) in a short-lived container from the planner image, which
has the projects and the city tools but none of the planner's access to the
city (no Docker socket, no city code, no push key).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
from psycopg_pool import PoolTimeout

from city import audits
from city.adapters.common import code_hash
from city.config import DEFAULT_SETTINGS_PATH, Settings
from city.dispatcher import deps
from city.dispatcher.git_runs import GitRuns
from city.dispatcher.helpers import (LOG_TAIL_LINES, clean_report, job_branch, mem_available_mb, parse_task_output,
                                     read_file_safely, remove_file_safely, reported_cost, tail_lines, write_file_safely)
from city.dispatcher.planner_runs import PlannerRuns
from city.dispatcher.upkeep import Upkeep
from city.dispatcher.watchers import Watchers
from city.dispatcher.worker_care import WorkerCare
from city.dispatcher.docker import Docker, DockerError, Mount, RunSpec
from city.dispatcher.quota import CHECK_FIRST, SOURCES, wake_time
from city.records import CHANNEL, Records
from city.workers.files import WORKER_REBUILD_KEY, cap_status, file_status, image_repo_name, scan

log = logging.getLogger("city.dispatcher")

HEARTBEAT = Path("/tmp/dispatcher-heartbeat")
REPORT_MAX_BYTES = 256 * 1024
TICK = 5.0
LEASE_BEAT_SECONDS = 60
ADAPTER_CODE = code_hash()          # the city's adapter code: a worker image must carry the same
PROBE_SECONDS = 60                  # the adapter code check of an image (python -m city.adapters version)
PROBE_RETRY_SECONDS = 600           # a check that could not tell is tried again after this long
IMAGE_CHECK_SECONDS = 60
KILLED_CODES = (137, 143)                       # SIGKILL, SIGTERM: stopped from outside
MAX_INTERRUPTIONS = 3                           # killed that many times in a row: failed
UNREACHABLE_SLEEP = 300                         # seconds a worker that lost its network sleeps before a test
WATCH_SECONDS = 15                              # a running job: lease, log tail and stop request this often
FIRST_WATCH_SECONDS = 3                         # the first log tail of a run, soon after its start
MAX_HANDOFFS = 5                                # handed off more often: back to the planner, to split it
STOP_WHEN = ("disabled", "removed", "locked")   # a running job's worker in one of these: finish the step, hand off
HANDOFF_WHY = {
    "time": "85% of its time budget used",
    "tokens": "85% of the job's token budget used",
    "stop": "its worker was stopped (disabled, removed or locked)",
    "patching": "the city is patching its images",
}
SHUTDOWN_SECONDS = 6                            # how long a stop waits for the runs' cleanup
LOGIN_DIR = "/login"


# ---------- files shared with job containers ----------


# ---------- the dispatcher ----------


class Dispatcher(PlannerRuns, Upkeep, Watchers, WorkerCare, GitRuns):
    def __init__(self, settings: Settings, records: Records, docker: Docker, dsn: str | None = None):
        self.base_settings = settings
        self.settings = settings
        self.records = records
        self.docker = docker
        self.dsn = dsn
        self.wake = asyncio.Event()
        self.jobs: dict[int, asyncio.Task] = {}          # job id -> its run
        self.job_worker: dict[int, int] = {}             # job id -> worker id
        self.stopped_for: dict[int, str] = {}            # job id -> why its STOP file was written
        self.git_tasks: dict[int, asyncio.Task] = {}
        self.worker_tasks: dict[int, asyncio.Task] = {}
        self._fingerprint: tuple | None = None
        self._last_scan = 0.0
        self._force_sync = False
        self._warned: set[str] = set()
        self._images_seen: dict[str, float] = {}         # image -> when it was last found
        self._image_checked: dict[str, tuple[str | None, float]] = {}     # image -> (problem, when)
        self._image_code: dict[str, tuple[bool | None, float]] = {}       # image id -> (same code?, when)
        self.stopping = False                            # shutting down: interrupted runs are not failures
        self.projects_root = Path(settings.projects_dir)
        self.previews: dict[int, asyncio.Task] = {}      # job id -> its preview build
        self.restarts: set[asyncio.Task] = set()
        self.output_at: dict[int, float] = {}            # job id -> when its log last changed (quiet time)
        self._tails: dict[int, str] = {}
        self.deps_locks: dict[str, asyncio.Lock] = {}    # "<project>/<key>" -> its install
        self.deps_in_use: dict[str, int] = {}            # "<project>/<key>" -> containers mounting it
        self._deps_pruned = 0.0
        self._jobs_pruned = 0.0
        self._history_pruned = float("-inf")
        self.background: dict[str, asyncio.Task] = {}    # long steps of a tick that run beside it
        self.repo_locks: dict[str, asyncio.Lock] = {}    # project folder -> one git writer at a time
        self._workspaces_pruned = float("-inf")
        self._workspaces_kept: set[int] = set()
        self._ideas_checked = 0.0
        self.review_task: asyncio.Task | None = None     # the automatic review running, if any
        self._review_checked = 0.0
        self._audit_checked = 0.0
        self._credcheck_checked = 0.0
        self._publish_checked = 0.0
        self._issues_checked: float | None = None        # monotonic time of the last GitHub check
        self.settings_path = os.environ.get("CITY_SETTINGS", DEFAULT_SETTINGS_PATH)

    def net(self, name: str) -> str:
        return "none" if name == "none" else f"{self.settings.compose_project}_{name}"

    async def local_model_available(self, worker: dict) -> bool:
        """Keep local-model jobs unclaimed when the optional models network is absent."""
        if (worker.get("config") or {}).get("network") != "models":
            return True
        if worker["status"] in STOP_WHEN:                 # disabled or removed: never turned into an error
            return False
        available = await self.docker.network_exists(self.net("models"))
        reason = "worker unavailable: local model service is not running"
        if not available:
            if worker["status"] != "error" or worker.get("last_error") != reason:
                await self.records.worker_set_status(worker["id"], "error", reason)
            return False
        if worker["status"] == "error" and worker.get("last_error") == reason:
            await self.records.worker_set_status(worker["id"], "idle")
            worker["status"], worker["last_error"] = "idle", None
        return True


    def login_volume(self, slug: str) -> str:
        return f"{self.settings.compose_project}_login-{slug}"

    def warn_once(self, key: str, msg: str, *args) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(msg, *args)

    # ----- start and stop -----

    async def recover(self) -> None:
        """After a reboot or a crash: remove leftover containers, return claimed
        jobs to ready (their workspace and commits are kept)."""
        for c in await self.docker.list("city.managed=1"):
            log.info("removing leftover container %s", c.get("Names"))
            await self.docker.remove(c["Id"])
        for job in await self.records.jobs_claimed():
            await self.records.job_requeue(job["id"], "reboot")
            await self.records.event(job["id"], job["worker_id"], "requeued", {"reason": "reboot"})
            log.info("job %s returned to ready after a restart", job["id"])
        n = await self.records.tasks_interrupted()
        if n:
            log.info("%d git tasks were interrupted", n)
        n = await self.records.wtasks_interrupted()
        if n:
            log.info("%d worker tasks (test, login) were interrupted", n)
        if await self.records.previews_interrupted():
            log.info("preview builds were interrupted")
        if await self.records.reviews_interrupted():
            log.info("an automatic review was interrupted")
        await self.records.stasks_interrupted(("restart",), "the dispatcher")
        if not self.settings.allow_paid_workers and await self.records.paid_lock():
            # Turning the setting off closes the first lock for good: PAID must be typed again.
            log.info("allow_paid_workers is false: the typed PAID confirmation was cleared")

    async def run(self, stop: asyncio.Event) -> None:
        self.projects_root.mkdir(mode=0o770, exist_ok=True)
        await self.recover()
        settings_watcher = asyncio.create_task(self.watch_settings())
        admin_notes_watcher = asyncio.create_task(self.watch_admin_notes())
        listener = asyncio.create_task(self.listen()) if self.dsn else None
        sampler = asyncio.create_task(self.sample_stats()) if self.docker is not None else None
        live = asyncio.create_task(self.sample_live()) if self.docker is not None else None
        log.info("dispatcher running: max_running=%s", self.settings.max_running)
        try:
            while not stop.is_set():
                try:
                    await self.tick()
                except Exception:  # noqa: BLE001 - keep the city running, log and retry
                    log.exception("dispatcher tick failed")
                HEARTBEAT.touch()
                self.wake.clear()
                waiter = asyncio.create_task(self.wake.wait())
                stopper = asyncio.create_task(stop.wait())
                await asyncio.wait({waiter, stopper}, timeout=TICK, return_when=asyncio.FIRST_COMPLETED)
                waiter.cancel()
                stopper.cancel()
        finally:
            # A stop (docker compose restart, a reboot) cancels the runs and waits a
            # little for their cleanup, while the Docker client and the database are
            # still open. A cancelled job stays claimed: recover() at the next start
            # returns it to ready. Docker gives the container 10 s before SIGKILL.
            self.stopping = True
            for t in (listener, sampler, live, settings_watcher, admin_notes_watcher):
                if t:
                    t.cancel()
            running = (list(self.jobs.values()) + list(self.git_tasks.values()) + list(self.worker_tasks.values())
                       + list(self.previews.values()) + ([self.review_task] if self.review_task else [])
                       + list(self.background.values()))
            for t in running:
                t.cancel()
            if running:
                await asyncio.wait(running, timeout=SHUTDOWN_SECONDS)


    async def listen(self) -> None:
        import psycopg

        while True:
            try:
                async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self.wake.set()
                    async for note in conn.notifies():
                        if note.payload == "workers":
                            self._force_sync = True      # a worker file or the paid lock changed
                        self.wake.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("LISTEN connection lost (%s); retrying in 5 s", type(exc).__name__)
                await asyncio.sleep(5)

    async def step(self, name: str, run) -> None:
        """One step of a tick. A step that fails is logged, and the next ones still run: a broken
        clean-up must not stop the jobs. A lost database ends the tick, for the next one."""
        try:
            await run()
        except (psycopg.OperationalError, PoolTimeout):
            raise
        except Exception:                        # noqa: BLE001
            log.exception("dispatcher: %s failed", name)

    def in_background(self, name: str, run) -> None:
        """A step that can take minutes (GitHub, a push check, a clean-up) never holds up the jobs."""
        if name in self.background and not self.background[name].done():
            return
        self.background[name] = asyncio.create_task(self.step(name, run))

    async def requeue_expired(self) -> None:
        for job_id in await self.records.jobs_requeue_expired(list(self.jobs)):
            log.info("job %s: lease expired, back to ready", job_id)

    async def tick(self) -> None:
        for run in (self.sync_workers, self.requeue_expired, self.wake_workers, self.start_git_tasks,
                    self.start_worker_tasks, self.start_restarts, self.start_jobs, self.start_previews,
                    self.pre_reviews, self.maybe_review, self.maybe_audit, self.file_ideas):
            await self.step(run.__name__, run)
        for run in (self.maybe_check_issues, self.maybe_check_credentials, self.maybe_publish, self.clean_up):
            self.in_background(run.__name__, run)


    def busy(self) -> int:
        """Containers that count toward max_running: jobs and preview builds."""
        return len(self.jobs) + len(self.previews)

    # ----- workers -----

    async def paid_confirmed(self) -> bool:
        """The first lock: allow_paid_workers in settings.toml AND PAID typed on the website."""
        return self.settings.allow_paid_workers is True and bool(await self.records.paid_confirmation())

    async def sync_workers(self, force: bool = False) -> None:
        now = time.monotonic()
        if not (force or self._force_sync) and now - self._last_scan < TICK - 0.5:
            return
        self._last_scan = now
        self._force_sync = False
        files = scan(self.settings.workers_dir)
        confirmed = await self.paid_confirmed()
        spent = await self.records.spend_month() if any(wf.cost_class == "paid" for wf in files) else {}
        entries = []
        for wf in files:
            status, reason = file_status(wf, self.settings.allow_paid_workers, confirmed)
            if wf.cost_class == "paid" and status not in ("locked", "error"):
                may_run, why = cap_status(wf.monthly_cap_eur, spent.get(wf.slug, 0.0))
                if not may_run:
                    status, reason = "locked", why
            entries.append({
                "slug": wf.slug, "name": wf.name, "adapter": wf.adapter or "unknown", "image": wf.image or "",
                "config_file": wf.path, "config": wf.config, "capabilities": wf.capabilities,
                "max_running": wf.effective_max_running, "cost_class": wf.cost_class, "status": status,
                "last_error": reason, "file_mtime": wf.mtime,
            })
        fingerprint = tuple((e["slug"], e["file_mtime"], e["status"], e["last_error"]) for e in entries)
        if fingerprint != self._fingerprint:
            await self.records.workers_sync(entries)
            self._fingerprint = fingerprint
            log.info("worker files: %s", ", ".join(f"{e['slug']}={e['status']}" for e in entries) or "none")

    def running_for(self, worker_id: int) -> int:
        return sum(1 for w in self.job_worker.values() if w == worker_id)

    async def refresh_worker_state(self, worker: dict) -> None:
        if worker["status"] in ("idle", "working"):
            want = "working" if self.running_for(worker["id"]) else "idle"
            if want != worker["status"] or worker.get("last_error"):
                await self.records.worker_set_status(worker["id"], want)

    # ----- jobs -----

    def memory_ok(self) -> bool:
        avail = mem_available_mb()
        need = self.settings.job_memory_mb + self.settings.memory_reserve_mb
        if avail is not None and avail < need:
            self.warn_once("memory", "waiting for memory: %s MB available, %s MB needed", avail, need)
            return False
        self._warned.discard("memory")
        return True

    async def image_ready(self, image: str) -> bool:
        if time.monotonic() - self._images_seen.get(image, -1e9) < 60:
            return True
        if await self.docker.image_exists(image):
            self._images_seen[image] = time.monotonic()
            return True
        return False

    async def image_problem(self, image: str) -> str | None:
        """Why a worker image may take no job now, or None. Starts with "image ": a worker
        in error for it goes back to idle by itself once the image is right."""
        cached = self._image_checked.get(image)
        if cached and time.monotonic() - cached[1] < IMAGE_CHECK_SECONDS:
            return cached[0]
        image_id = await self.docker.image_id(image)
        if not image_id:
            problem = f"image {image} is not built: docker compose --profile workers build"
        else:
            verdict, at = self._image_code.get(image_id, (None, None))
            if at is None or (verdict is None and time.monotonic() - at > PROBE_RETRY_SECONDS):
                verdict = await self.adapter_code_ok(image)
                self._image_code[image_id] = (verdict, time.monotonic())
            problem = None if verdict is not False else (
                f"image {image} has other adapter code than the city (built before the last update): "
                "docker compose --profile workers build")
        self._image_checked[image] = (problem, time.monotonic())
        return problem

    async def adapter_code_ok(self, image: str) -> bool | None:
        """Does the image carry the city's adapter code? None when the check cannot tell:
        the jobs then run, and the check is tried again later."""
        rs = RunSpec(image=image, cmd=["version"], network="none", memory_mb=128, pids=64, tmpfs_mb=16,
                     labels={"city.role": "probe"})
        cid = None
        try:
            cid = await self.docker.create(f"city-probe-{secrets.token_hex(4)}", rs.to_api())
            await self.docker.start(cid)
            await asyncio.wait_for(self.docker.wait(cid), PROBE_SECONDS)
            out, err = await self.docker.logs(cid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a check that fails never stops the city
            log.warning("adapter code check of %s failed: %s: %s", image, type(exc).__name__, exc)
            return None
        finally:
            if cid:
                await self.remove_quietly(cid)
        ok, result, _ = parse_task_output(out, "the adapter code check")
        if ok and "code" in result:
            if result["code"] != ADAPTER_CODE:
                log.warning("image %s has adapter code %s, the city %s", image, result["code"], ADAPTER_CODE)
            return result["code"] == ADAPTER_CODE
        if "usage: python -m city.adapters" in out + err:      # an adapter older than this check
            log.warning("image %s has adapter code older than the city's", image)
            return False
        return None

    @staticmethod
    def _is_stale_adapter_problem(problem: str | None) -> bool:
        return bool(problem and "other adapter code" in problem)

    async def request_worker_rebuild(self, image: str) -> int | None:
        """File one forced patch task per image per adapter code hash, unless a patch run is active."""
        name = image_repo_name(image)
        if not name:
            return None
        state = await self.records.state_get(WORKER_REBUILD_KEY) or {}
        images = dict(state.get("images") or {})
        if (images.get(name) or {}).get("hash") == ADAPTER_CODE:
            return None
        if await self.records.patch_running():
            return None
        tid = await self.records.stask_create("patch", "dispatcher", {"force": True, "only": [name]})
        if tid is None:
            return None
        images[name] = {
            "hash": ADAPTER_CODE,
            "task_id": tid,
            "status": "requested",
            "requested_at": datetime.now(UTC).isoformat(),
        }
        await self.records.state_set(WORKER_REBUILD_KEY, {"images": images})
        log.info("requested forced patch for stale worker image %s (task #%s, code %s)", name, tid, ADAPTER_CODE)
        return tid

    async def start_jobs(self) -> None:
        city = await self.records.city_paused()
        if city:
            if "city" not in self._warned:
                log.info("the city is paused (by %s): no job starts", city.get("by"))
                self._warned.add("city")
            return
        self._warned.discard("city")
        paused = await self.records.claims_paused()
        only: set[str] | None = None
        if paused:
            if "claims" not in self._warned:
                log.info("job claims paused (%s, by %s)", paused.get("reason"), paused.get("by"))
                self._warned.add("claims")
            if paused.get("reason") != "testing":
                return
            only = {"drill"}                     # the tester's drills run while it holds the queue
        else:
            self._warned.discard("claims")
        now = datetime.now(UTC)
        workers = sorted(
            await self.records.workers_list(),
            key=lambda worker: ((worker.get("config") or {}).get("rank", 50), worker["slug"]),
        )
        available_capabilities = []
        for worker in workers:
            config = worker.get("config") or {}
            capabilities = set(worker.get("capabilities") or [])
            if only is not None:
                capabilities.intersection_update(only)
            available = (
                config.get("enabled") is True
                and worker["status"] in ("idle", "working")
                and worker["available_at"] <= now
                and worker["max_running"] - self.running_for(worker["id"]) > 0
            )
            available_capabilities.append(capabilities if available else set())

        deferred: set[tuple[str, str]] = set()

        def log_deferred() -> None:
            if deferred:
                entries = ", ".join(f"{slug}={capability}" for slug, capability in sorted(deferred))
                log.info("workers saved ordinary capabilities for weaker available workers this tick: %s", entries)

        audit_open = False
        if any((w.get("config") or {}).get("only_during") == "audit" for w in workers):
            audit_open = (await self.records.state_get(audits.LAST_KEY) or {}).get("date") == now.date().isoformat()
        for index, w in enumerate(workers):
            only_kinds = None
            if (w.get("config") or {}).get("only_during") == "audit" and not audit_open:
                # Outside its audit days it still answers members' chat questions, but only while no
                # other worker could take one (all asleep, busy or off).
                others = set().union(*(c for i, c in enumerate(available_capabilities) if i != index))
                if "research" in others or "research" not in (w.get("capabilities") or []):
                    available_capabilities[index].clear()      # an audit-day worker outside its window
                    continue
                only_kinds = ["chat"]
                available_capabilities[index].clear()     # it takes no other job: nobody waits for it
            if not await self.local_model_available(w):
                available_capabilities[index].clear()
                continue
            if w["status"] == "error" and (w["last_error"] or "").startswith("image "):
                problem = await self.image_problem(w["image"])
                if problem:
                    if problem != w["last_error"]:
                        await self.records.worker_set_status(w["id"], "error", problem)
                    if self._is_stale_adapter_problem(problem):
                        await self.request_worker_rebuild(w["image"])
                    available_capabilities[index].clear()
                    continue
                await self.records.worker_set_status(w["id"], "idle")    # the image was (re)built since
                w["status"] = "idle"
            if w["status"] not in ("idle", "working") or w["available_at"] > now:
                available_capabilities[index].clear()
                continue
            if w["cost_class"] == "paid" and not await self.paid_may_run(w):
                available_capabilities[index].clear()
                continue
            free = w["max_running"] - self.running_for(w["id"])
            while free > 0 and self.busy() < self.settings.max_running:
                problem = await self.image_problem(w["image"])
                if problem:
                    await self.records.worker_set_status(w["id"], "error", problem)
                    if self._is_stale_adapter_problem(problem):
                        await self.request_worker_rebuild(w["image"])
                    available_capabilities[index].clear()
                    break
                if not self.memory_ok():
                    log_deferred()
                    return
                weaker_capabilities = set().union(*available_capabilities[:index]) if index and not only_kinds else set()
                save_for = set((w.get("config") or {}).get("save_for") or [])
                caps = [c for c in w["capabilities"] if (only is None or c in only)
                        and (c in save_for or c not in weaker_capabilities)]
                deferred.update((w["slug"], c) for c in w["capabilities"]
                                if (only is None or c in only) and c not in save_for and c in weaker_capabilities)
                if not caps:
                    break
                job = await self.records.job_claim(w["id"], caps, kinds=only_kinds, busy=list(self.jobs))
                if not job:
                    break
                log.info("job %s claimed by %s", job["id"], w["slug"])
                self.job_worker[job["id"]] = w["id"]
                self.jobs[job["id"]] = asyncio.create_task(self.run_job(job, w))
                free -= 1
            await self.refresh_worker_state(w)
        log_deferred()

    async def paid_may_run(self, w: dict) -> bool:
        """Checked again right before every paid start, with fresh values: the sync
        already locks paid workers, this is the second line of defence."""
        cost = (w.get("config") or {}).get("cost", {})
        if not (await self.paid_confirmed() and cost.get("i_accept_charges") is True
                and cost.get("monthly_cap_eur")):
            return False
        if self.running_for(w["id"]):
            return False            # one paid run at a time, so the cap is checked before each
        spent = (await self.records.spend_month()).get(w["slug"], 0.0)
        may_run, why = cap_status(float(cost["monthly_cap_eur"]), spent)
        if not may_run:
            await self.records.worker_set_status(w["id"], "locked", why)
            self._force_sync = True
        return may_run

    async def record_spend(self, w: dict, data: dict | None, *, job_id: int | None = None,
                           task_id: int | None = None) -> None:
        """After a paid run: what it reported, or the whole cap when it reported nothing."""
        cost = reported_cost(data)
        if cost is None:
            cap = float((w.get("config") or {}).get("cost", {}).get("monthly_cap_eur") or 0)
            await self.records.spend_add(w["id"], cap, True, "the run reported no cost: counted as the whole cap",
                                         job_id=job_id, task_id=task_id)
            log.warning("paid worker %s: the run reported no cost; counted as its whole cap", w["slug"])
        else:
            await self.records.spend_add(w["id"], cost, False, "reported by the adapter", job_id=job_id,
                                         task_id=task_id)
        self._force_sync = True

    def worker_env(self, worker: dict) -> tuple[dict[str, str], list[tuple[str, str]]]:
        """Environment and volumes shared by a worker's job, test and login containers."""
        cfg = worker["config"]
        model = cfg.get("model", {})
        env = {
            "CITY_ADAPTER": worker["adapter"], "CITY_WORKER": worker["slug"],
            "CITY_MODEL": model.get("name", ""), "CITY_MODEL_ENDPOINT": model.get("endpoint", ""),
            "CITY_EDIT_FORMAT": model.get("edit_format", ""),
            "CITY_OPTIONS": json.dumps(cfg.get("options") or {}),
            "HOME": "/tmp/home",
        }
        volumes = []
        if cfg.get("login"):
            env["CITY_LOGIN_DIR"] = LOGIN_DIR
            volumes.append((self.login_volume(worker["slug"]), LOGIN_DIR))
        return env, volumes

    async def ensure_volumes(self, worker: dict, volumes: list[tuple[str, str]]) -> None:
        for name, _ in volumes:
            await self.docker.volume_create(name, {"city.managed": "1", "city.role": "login",
                                                   "city.worker": worker["slug"]})

    async def run_job(self, job: dict, worker: dict) -> None:
        job_id = job["id"]
        lease = asyncio.create_task(self.keep_lease(job_id))
        try:
            await self._run_job(job, worker)
        except asyncio.CancelledError:
            if self.stopping:
                log.info("job %s: interrupted by the dispatcher's stop; it returns to ready at the next start", job_id)
                return
            raise
        except Exception as exc:  # noqa: BLE001
            if self.stopping:          # not the job's fault: leave it claimed for recover()
                log.info("job %s: interrupted by the dispatcher's stop (%s)", job_id, type(exc).__name__)
                return
            if isinstance(exc, httpx.TransportError):
                await self.docker_unreachable(job_id, worker, exc)
                return
            if isinstance(exc, (psycopg.OperationalError, PoolTimeout)):
                # Not the job's fault: it stays claimed, its lease runs out, and it goes on from its commits.
                log.warning("job %s: the database went away during its run; it returns to ready", job_id)
                return
            log.exception("job %s: dispatcher error", job_id)
            await self.records.job_finish(job_id, "failed", error=f"dispatcher error: {type(exc).__name__}: {exc}"[:2000])
        finally:
            lease.cancel()
            self.jobs.pop(job_id, None)
            self.job_worker.pop(job_id, None)
            self.stopped_for.pop(job_id, None)
            self.output_at.pop(job_id, None)
            self._tails.pop(job_id, None)
            # During a stop the database may be closed already: a reboot stops Docker
            # too, and removing the container can outlast SHUTDOWN_SECONDS. The next
            # start's recover() sets the worker's state right.
            self.wake.set()
            if not self.stopping:
                w = next((x for x in await self.records.workers_list() if x["id"] == worker["id"]), None)
                if w:
                    await self.refresh_worker_state(w)

    async def keep_lease(self, job_id: int) -> None:
        """The job is this dispatcher's for its whole run: preparing the workspace, installing
        dependencies and collecting the branch can each outlast a lease."""
        while True:
            await asyncio.sleep(LEASE_BEAT_SECONDS)
            try:
                await self.records.job_renew_lease(job_id)
            except Exception as exc:             # noqa: BLE001
                log.warning("job %s: could not renew the lease: %s", job_id, type(exc).__name__)

    async def _run_job(self, job: dict, worker: dict) -> None:
        job_id = job["id"]
        project = await self.records.project_get(job["project_id"])
        pdir = self.projects_root / project["name"]
        branch = job_branch(job)
        cfg = worker["config"]

        # 1. Workspace: fetch the remote, then a full clone on the job's own branch,
        #    from repo's default branch, with the jobs it depends on merged in.
        ok, res, out = await self.git("prepare", {
            "job_id": job_id, "branch": branch, "default_branch": project["default_branch"] or "main",
            "dependencies": await self.records.job_branches(job.get("depends_on") or []),
            "base_commit": job.get("base_commit"),
        }, pdir, network=bool(project["repo_url"]), credential=project.get("credential"))
        if not ok:
            await self.records.job_finish(job_id, "failed", error=f"could not prepare the workspace: {res}")
            return
        base = res.get("base_commit") or job.get("base_commit")
        if res.get("fetch_error"):
            log.warning("job %s: the remote gave no answer, it starts from the city's copy: %s", job_id, res["fetch_error"])
            await self.records.event(job_id, worker["id"], "fetch failed", {"error": res["fetch_error"]})
        if res.get("created"):
            await self.records.job_prepared(job_id, branch, base, res["workdir"])
            if res.get("dependencies_merged"):
                await self.records.event(job_id, worker["id"], "dependencies merged",
                                         {"branches": res["dependencies_merged"]})
        logs_dir = pdir / "logs" / str(job_id)
        work_dir = pdir / "work" / str(job_id)
        node_modules = await self.job_deps(job_id, project, work_dir, worker)
        task = {
            "id": job_id, "project": project["name"], "title": job["title"], "goal": job["goal"],
            "context": job["context"], "done_criteria": job["done_criteria"], "capability": job["capability"],
            "branch": branch, "base_commit": base, "attempt": job["attempts"],
            "handoff_count": job["handoff_count"], "planner_feedback": job.get("planner_feedback"),
            "resumed_from": job.get("resumed_from"), "token_budget": job.get("token_budget"),
            "previous_outcome": (job.get("report") or {}).get("outcome"),
            "answers": await self.records.job_answers_for(job.get("depends_on") or []),
            "build": {"node_modules": node_modules is not None,
                      "build_cmd": (project.get("build_cmd") or "").strip() if node_modules is not None else ""},
        }
        write_file_safely(logs_dir, "job.json", json.dumps(task, indent=2).encode())
        # The last run's report (kept in the database) must not pass for this run's
        # if this container dies before it writes one; an old stop request must not
        # stop this run.
        remove_file_safely(logs_dir, "report.json")
        remove_file_safely(logs_dir, "STOP")

        # 2. The job container.
        minutes = int(cfg.get("limits", {}).get("job_minutes", 60))
        env, volumes = self.worker_env(worker)
        env.update({"CITY_JOB_ID": str(job_id), "CITY_JOB_MINUTES": str(minutes)})
        if job.get("kind") == "chat" and (job.get("pre_review") or {}).get("canary"):
            from city.chatguard import CANARY_ENV          # a leak of it in the answer = a prompt injection worked
            env[CANARY_ENV] = job["pre_review"]["canary"]
        await self.ensure_volumes(worker, volumes)
        mounts, extra, held = [Mount(str(work_dir), "/work"), Mount(str(logs_dir), "/logs")], {}, None
        if node_modules is not None:
            # The shared install, read-only: the worker can build without downloading anything.
            more, extra = deps.mounts_for(node_modules, "/work")
            mounts += more
            held = deps.hold(self, node_modules)
            env.update({k: v for k, v in deps.node_env(self.settings).items() if k != "HOME"})
            env["NODE_OPTIONS"] = f"--max-old-space-size={max(256, self.settings.job_memory_mb - 512)}"
        spec = RunSpec(
            image=worker["image"],
            env=env,
            mounts=mounts,
            volumes=volumes,
            network=self.net(cfg.get("network", "none")),
            memory_mb=self.settings.job_memory_mb,
            tmpfs_mb=512,
            tmpfs_extra=extra,
            workdir="/work",
            labels={"city.role": "job", "city.job": str(job_id), "city.worker": worker["slug"],
                    "city.project": project["name"]},
        )
        name = f"city-job-{job_id}-{job['attempts']}-{secrets.token_hex(3)}"
        try:
            cid = await self.docker.create(name, spec.to_api())
        except BaseException:
            deps.release(self, held)
            raise
        try:
            await self.docker.start(cid)
            await self.records.job_started(job_id, cid)
            self.output_at[job_id] = time.time()
            await self.records.event(job_id, worker["id"], "started", {"container": name, "image": worker["image"]})
            log.info("job %s: container %s started", job_id, name)
            code, timed_out, cancelled = await self.watch(job_id, cid, minutes, worker["id"], logs_dir)
            info = await self.docker.inspect(cid) or {}
            oom = bool(info.get("State", {}).get("OOMKilled"))
            try:
                stdout, stderr = await self.docker.logs(cid, tail=LOG_TAIL_LINES * 2)
            except DockerError:                  # removed from outside (docker rm -f): its log is gone
                stdout, stderr = "", "(the container was removed before its log could be read)"
        finally:
            await self.remove_quietly(cid)
            deps.release(self, held)
        log_tail = tail_lines(stdout + ("\n" + stderr if stderr.strip() else ""))

        # 3. The report, and the branch brought back into the main repository.
        report = clean_report(read_file_safely(logs_dir, "report.json", REPORT_MAX_BYTES))
        if worker["cost_class"] == "paid":
            await self.record_spend(worker, report, job_id=job_id)
        verified = None
        if base:
            ok, res, _ = await self.git("collect", {"job_id": job_id, "branch": branch, "base_commit": base},
                                        pdir, network=False)
            verified = res if ok else {"error": res}
            if ok and "diff" in res:
                diff, truncated = res.pop("diff"), bool(res.pop("diff_truncated", False))
                await self.records.job_diff_save(job_id, diff, truncated, res.get("head"))
        if cancelled:
            await self.records.job_renew_lease(job_id, log_tail)
            await self.records.event(job_id, worker["id"], "stopped", {"reason": "cancelled"})
            return
        if report is not None and report.get("quota") and not timed_out:
            await self.quota_hit(job_id, worker, report, log_tail, verified)
            return
        if report is not None and report.get("outcome") == "handoff" and not timed_out:
            await self.handed_off(job_id, worker, report, log_tail, verified, code)
            return
        if report is not None and report.get("outcome") == "unreachable" and not timed_out:
            await self.unreachable(job_id, worker, report, log_tail, verified)
            return
        if report is not None and not timed_out:
            await self.records.worker_quota_ok(worker["id"])
            report.update({"exit_code": code, "oom_killed": oom, "verified": verified})
            await self.records.job_finish(job_id, "in_review", report=report, log_tail=log_tail)
            await self.records.event(job_id, worker["id"], "report", {
                "outcome": report.get("outcome"), "exit_code": code,
                "commits": (verified or {}).get("commits"), "files": len((verified or {}).get("files") or []),
            })
            log.info("job %s: report written (%s), in review", job_id, report.get("outcome"))
            await self.build_check(job_id, project, verified, worker["id"])
            return
        if report is None and not timed_out and (oom or code in KILLED_CODES):
            await self.job_killed(job_id, worker, code, log_tail, oom=oom)
            return
        if timed_out:
            error = f"stopped after its {minutes}-minute time limit"
        else:
            error = f"the container exited with code {code} without writing a report"
        await self.records.job_finish(job_id, "failed", report={"verified": verified} if verified else None,
                                      log_tail=log_tail, error=error)
        await self.records.event(job_id, worker["id"], "failed", {"error": error, "exit_code": code})
        log.info("job %s failed: %s", job_id, error)

    async def job_deps(self, job_id: int, project: dict, work_dir: Path, worker: dict) -> Path | None:
        """The shared node_modules for a job's workspace (installed once per lockfile), or None."""
        try:
            node_modules = await deps.ensure(self, project, work_dir)
        except deps.DepsError as exc:
            log.info("job %s: no shared dependencies: %s", job_id, str(exc).splitlines()[0])
            await self.records.event(job_id, worker["id"], "dependencies failed", {"error": str(exc)[-1500:]})
            return None
        except (OSError, DockerError) as exc:
            log.warning("job %s: no shared dependencies: %s", job_id, exc)
            return None
        finally:
            await self.records.job_renew_lease(job_id)      # a first install can take minutes
        return node_modules

    async def build_check(self, job_id: int, project: dict, verified: dict | None, worker_id: int | None) -> None:
        """A job in review with commits is built (its preview), when its project has preview settings."""
        if (not self.settings.build_on_review or not (verified or {}).get("commits")
                or project.get("output_dir") is None
                or not ((project.get("build_cmd") or "").strip() or (project.get("install_cmd") or "").strip())):
            return
        if await self.records.preview_request(job_id, "city"):
            await self.records.event(job_id, worker_id, "build check", {"head": str((verified or {}).get("head", ""))[:12]})
            log.info("job %s: build check queued", job_id)


    async def remove_quietly(self, cid: str) -> None:
        """Remove a container in a cleanup step: a failure (the Docker client closing
        during a stop) is logged, and never hides why the step ended. A container
        left behind is removed by recover() at the next start."""
        try:
            await self.docker.remove(cid)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not remove container %s: %s: %s", cid[:12], type(exc).__name__, exc)

    async def quota_hit(self, job_id: int, worker: dict, report: dict, log_tail: str, verified: dict | None) -> None:
        """The worker sleeps until its quota resets; the job, its work committed by the
        adapter and its handoff written, goes back to ready for any other worker at once."""
        now = datetime.now(UTC)
        quota = (worker.get("config") or {}).get("quota") or {}
        hours = quota.get("window_hours", 24)
        if not isinstance(hours, int) or isinstance(hours, bool) or hours <= 0:
            hours = 24
        window_start = now - timedelta(hours=hours)
        fresh = await self.records.worker_get(worker["id"]) or worker
        until, source = wake_time(report, (worker.get("config") or {}).get("limits") or {},
                                  fresh.get("quota_hits") or 0, now)
        note = f"quota reached: sleeping until {until:%Y-%m-%d %H:%M} UTC ({SOURCES[source]})"
        await self.records.worker_sleep(worker["id"], until, source in CHECK_FIRST, note)
        report.update({"verified": verified})
        status = await self.records.job_handoff(job_id, "quota", f"{worker['slug']}: {note}", log_tail,
                                                report=report, max_handoffs=MAX_HANDOFFS)
        await self.records.event(job_id, worker["id"], "quota_hit", {
            "until": until.isoformat(timespec="seconds"), "source": source,
            "message": report.get("quota_message") or "", "commits": (verified or {}).get("commits"),
        })
        try:
            from city.notify_push import push_all
            await push_all(self.records, "Worker quota hit", f"Worker {worker['slug']} hit its quota", "/city/usage")
        except Exception:  # noqa: BLE001 - notification delivery must never affect quota recovery
            log.exception("could not notify about quota hit for worker %s", worker["slug"])
        log.info("job %s: %s hit its quota; it sleeps until %s (%s), the job is %s",
                 job_id, worker["slug"], until.isoformat(timespec="minutes"), source,
                 "back to ready" if status == "ready" else f"{status} (handed off too often)")
        # Observations are helpful for configuration, but must never prevent the
        # worker sleeping or the quota job being returned to the queue.
        try:
            reset = worker.get("last_quota_reset_at")
            if reset:
                reset = reset if isinstance(reset, datetime) else datetime.fromisoformat(str(reset).replace("Z", "+00:00"))
                if reset.tzinfo is None:
                    reset = reset.replace(tzinfo=UTC)
                window_start = max(window_start, reset.astimezone(UTC))
            usage_rows = await self.records.usage_window_jobs(worker["id"], window_start, exclude_job_id=job_id)
            observed_tokens = sum(int(row["tokens_used"]) for row in usage_rows
                                  if row.get("tokens_used") is not None)
            if report.get("tokens_used") is not None:
                observed_tokens += int(report["tokens_used"])
            state = await self.records.state_get("observed_limits") or {"workers": {}}
            observations = state.get("workers") or {}
            previous = observations.get(worker["slug"])
            if not isinstance(previous, dict) or observed_tokens > int(previous.get("tokens", 0)):
                observations[worker["slug"]] = {
                    "tokens": observed_tokens, "at": now.isoformat(timespec="seconds")}
            await self.records.state_set("observed_limits", {"workers": observations})
        except Exception:  # noqa: BLE001
            log.exception("could not record observed token limit for worker %s", worker["slug"])

    async def handed_off(self, job_id: int, worker: dict, report: dict, log_tail: str, verified: dict | None,
                         code: int) -> None:
        """The run stopped early (85% of its budget, or a stop request) and left a
        handoff: the job goes back to ready for any worker, with its work committed.
        Handed off more than MAX_HANDOFFS times, it waits in review for the planner."""
        await self.records.worker_quota_ok(worker["id"])
        report.update({"exit_code": code, "verified": verified})
        patching = self.stopped_for.pop(job_id, None) == "patching" and report.get("handoff_reason") == "stop"
        why = HANDOFF_WHY["patching" if patching else report.get("handoff_reason") or ""] \
            if (patching or report.get("handoff_reason") in HANDOFF_WHY) else "it stopped early"
        # A handoff for a patch run is the city's doing: it never counts against the job's cap.
        status = await self.records.job_handoff(
            job_id, "patching" if patching else "handoff", f"{worker['slug']} handed it off: {why}", log_tail,
            report=report, max_handoffs=None if patching else MAX_HANDOFFS)
        await self.records.event(job_id, worker["id"], "handoff", {
            "reason": report.get("handoff_reason"), "by": report.get("handoff_by"),
            "commits": (verified or {}).get("commits"), "status": status,
        })
        log.info("job %s: %s handed it off (%s, handoff written by the %s); the job is %s", job_id, worker["slug"],
                 report.get("handoff_reason"), report.get("handoff_by"), status)

    async def job_killed(self, job_id: int, worker: dict, code: int, log_tail: str, *, oom: bool = False) -> None:
        """Stopped from outside (docker kill, the host's OOM killer, a daemon restart),
        or by its own memory cap (only that container stops): it runs again in the
        same workspace, from its last commit, unless that happened MAX_INTERRUPTIONS
        times in a row."""
        mb = self.settings.job_memory_mb
        how = f"hit its memory cap ({mb} MB)" if oom else f"was stopped from outside (exit {code})"
        status = await self.records.job_interrupted(
            job_id,
            f"its container {how} before it wrote a report: back to ready",
            f"its container {'hit its memory cap' if oom else 'was stopped from outside'} {MAX_INTERRUPTIONS} times"
            f" in a row ({how})",
            MAX_INTERRUPTIONS, log_tail, pause_reason="oom" if oom else "killed")
        reason = "oom" if oom else "killed"
        if status == "ready":
            await self.records.event(job_id, worker["id"], "requeued", {"reason": reason, "exit_code": code})
            log.info("job %s: container %s, back to ready", job_id, how)
        elif status == "failed":
            await self.records.event(job_id, worker["id"], "failed", {
                "error": f"{reason} {MAX_INTERRUPTIONS} times in a row", "exit_code": code})
            log.info("job %s failed: its container %s %s times in a row", job_id, how, MAX_INTERRUPTIONS)

    async def docker_unreachable(self, job_id: int, worker: dict, exc: Exception) -> None:
        """The Docker daemon did not answer in time (busy, or restarting): not the
        job's fault. Once no container of the job is left running, it goes back to
        ready, counted like a kill (three in a row fail it). If even that cannot be
        checked, the job stays claimed and its lease expiry brings it back."""
        why = f"{type(exc).__name__}: {exc}".strip(": ")[:200]
        try:
            for c in await self.docker.list(f"city.job={job_id}"):
                await self.docker.remove(c["Id"])
        except Exception as again:  # noqa: BLE001
            log.warning("job %s: Docker did not answer (%s), nor when asked to clean up (%s): the job waits for "
                        "its lease to expire", job_id, why, type(again).__name__)
            return
        status = await self.records.job_interrupted(
            job_id, f"the Docker daemon did not answer in time ({why}): back to ready",
            f"the Docker daemon did not answer in time {MAX_INTERRUPTIONS} times in a row ({why})",
            MAX_INTERRUPTIONS, pause_reason="docker")
        await self.records.event(job_id, worker["id"], "requeued" if status == "ready" else "failed",
                                 {"reason": "docker", "error": why})
        log.warning("job %s: the Docker daemon did not answer in time (%s); the job is %s", job_id, why, status)

    async def unreachable(self, job_id: int, worker: dict, report: dict, log_tail: str,
                          verified: dict | None) -> None:
        """The worker lost its network (the model server or its provider does not
        answer). It sleeps a few minutes, then a test request decides; the job, its
        work committed and a handoff written, goes back to ready for any worker.
        Not the job's fault: it never counts against its handoff cap."""
        until = datetime.now(UTC) + timedelta(seconds=UNREACHABLE_SLEEP)
        why = (report.get("unreachable_message") or "no detail")[:200]
        note = f"network unreachable ({why}): sleeping until {until:%H:%M} UTC, then a test request"
        await self.records.worker_sleep(worker["id"], until, True, note)
        report.update({"verified": verified})
        status = await self.records.job_handoff(job_id, "unreachable", f"{worker['slug']}: {note}", log_tail,
                                                report=report, max_handoffs=None)
        await self.records.event(job_id, worker["id"], "unreachable", {
            "message": why, "until": until.isoformat(timespec="seconds"),
            "commits": (verified or {}).get("commits"), "status": status})
        log.info("job %s: %s lost its network (%s); it sleeps until %s, the job is %s", job_id, worker["slug"],
                 why, until.isoformat(timespec="minutes"), status)

    # ----- sleeping workers -----


    async def watch(self, job_id: int, cid: str, minutes: int, worker_id: int | None = None,
                    logs_dir: Path | None = None) -> tuple[int, bool, bool]:
        """Wait for the container; renew the lease and save the log tail every WATCH_SECONDS.
        When the job's worker gets disabled, removed or locked, write the STOP file:
        the adapter finishes its current step and hands the job off.
        Returns (exit code, timed out, cancelled)."""
        deadline = time.monotonic() + minutes * 60
        waiter = asyncio.create_task(self.docker.wait(cid))
        timed_out = cancelled = stop_sent = False
        first = True
        try:
            while True:
                # the first look comes early: the job's page and card show this run's log, not the last one's
                wait_s = min(FIRST_WATCH_SECONDS, WATCH_SECONDS) if first else WATCH_SECONDS
                done, _ = await asyncio.wait({waiter}, timeout=wait_s)
                first = False
                if done:
                    try:
                        return waiter.result(), timed_out, cancelled
                    except DockerError as exc:
                        if exc.status != 404:
                            raise
                        log.info("job %s: its container was removed from outside", job_id)
                        return 137, timed_out, cancelled        # as killed: the job runs again
                try:
                    out, err = await self.docker.logs(cid, tail=60)
                    tail = tail_lines(out + err, 60)
                    if tail != self._tails.get(job_id):
                        self._tails[job_id] = tail
                        self.output_at[job_id] = time.time()
                    status = await self.records.job_renew_lease(job_id, tail)
                except (DockerError, OSError, httpx.TransportError, psycopg.OperationalError, PoolTimeout) as exc:
                    log.warning("job %s: could not renew the lease: %s", job_id, exc)
                    continue
                if status != "claimed" and not cancelled:
                    log.info("job %s was %s: stopping its container", job_id, status)
                    cancelled = True
                    await self.docker.kill(cid)
                elif time.monotonic() > deadline and not timed_out:
                    timed_out = True
                    await self.docker.kill(cid)
                elif not stop_sent and worker_id is not None and logs_dir is not None:
                    w = await self.records.worker_get(worker_id)
                    paused = await self.records.claims_paused()
                    if paused and paused.get("reason") == "patching" and not (w and w["status"] in STOP_WHEN):
                        stop_sent = True
                        self.stopped_for[job_id] = "patching"
                        write_file_safely(logs_dir, "STOP", b"the city is patching its images\n")
                        await self.records.event(job_id, worker_id, "stop_requested", {"city": "patching"})
                        log.info("job %s: the city is patching: asking it to finish its step and hand off", job_id)
                    elif w and w["status"] in STOP_WHEN:
                        stop_sent = True
                        # A locked worker (the paid lock closed, the monthly cap reached) makes no
                        # more model calls: it stops at once, and the city writes the handoff.
                        no_model = "\nno-model" if w["status"] == "locked" else ""
                        write_file_safely(logs_dir, "STOP", f"the worker was {w['status']}{no_model}\n".encode())
                        await self.records.event(job_id, worker_id, "stop_requested", {"worker": w["status"]})
                        log.info("job %s: its worker is %s: asking it to finish its step and hand off",
                                 job_id, w["status"])
        finally:
            if not waiter.done():
                waiter.cancel()
