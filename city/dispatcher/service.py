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

The class is made of parts, one file each: this one (the loop, the claims),
picker.py (which worker may take which job), job_runs.py (one job's run, from claim to result),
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
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg_pool import PoolTimeout

from city import audits
from city.chat import CAPABILITY
from city.adapters.common import code_hash
from city.config import DEFAULT_SETTINGS_PATH, Settings
from city.dispatcher.docker import Docker, RunSpec
from city.dispatcher.git_runs import GitRuns
from city.dispatcher.helpers import mem_available_mb, parse_task_output, reported_cost
from city.dispatcher.job_runs import STOP_WHEN, JobRuns
from city.dispatcher.picker import Picker, audit_only, awake
from city.dispatcher.planner_runs import PlannerRuns
from city.dispatcher.upkeep import Upkeep
from city.dispatcher.watchers import Watchers
from city.dispatcher.worker_care import WorkerCare
from city.records import CHANNEL, Records
from city.workers.files import WORKER_REBUILD_KEY, cap_status, file_status, image_repo_name, scan

log = logging.getLogger("city.dispatcher")

HEARTBEAT = Path("/tmp/dispatcher-heartbeat")
TICK = 5.0
ADAPTER_CODE = code_hash()          # the city's adapter code: a worker image must carry the same
PROBE_SECONDS = 60                  # the adapter code check of an image (python -m city.adapters version)
PROBE_RETRY_SECONDS = 600           # a check that could not tell is tried again after this long
IMAGE_CHECK_SECONDS = 60
SHUTDOWN_SECONDS = 6                            # how long a stop waits for the runs' cleanup
LOGIN_DIR = "/login"


# ---------- the dispatcher ----------


class Dispatcher(JobRuns, PlannerRuns, Upkeep, Watchers, WorkerCare, GitRuns):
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
        self.answers_lock = asyncio.Lock()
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
        for run in await self.records.reviews_interrupted():
            log.info("automatic run %s (%s) was interrupted", run["id"], run["kind"])
            if run["kind"] == "audit":           # a deploy in the middle of an audit must not cost its day
                await self.audit_ended(run["id"])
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

    async def claims_open(self) -> tuple[bool, set[str] | None]:
        """(may jobs start, the only capabilities that may: None for all). Logged once per pause."""
        city = await self.records.city_paused()
        if city:
            if "city" not in self._warned:
                log.info("the city is paused (by %s): no job starts", city.get("by"))
                self._warned.add("city")
            return False, None
        self._warned.discard("city")
        paused = await self.records.claims_paused()
        if not paused:
            self._warned.discard("claims")
            return True, None
        if "claims" not in self._warned:
            log.info("job claims paused (%s, by %s)", paused.get("reason"), paused.get("by"))
            self._warned.add("claims")
        return paused.get("reason") == "testing", {"drill"}      # the tester's drills run while it holds the queue

    async def start_jobs(self) -> None:
        """Offer each worker, the weakest first, the ready jobs it may take (picker.py says which)."""
        may_start, only = await self.claims_open()
        if not may_start:
            return
        now = datetime.now(UTC)
        workers = await self.records.workers_list()
        audit_open = any(audit_only(w) for w in workers) and \
            (await self.records.state_get(audits.LAST_KEY) or {}).get("date") == now.date().isoformat()
        picker = Picker(workers, self.running_for, now, only=only, audit_open=audit_open)
        deferred: set[tuple[str, str]] = set()
        for index, worker in enumerate(picker.workers):
            kinds = picker.kinds(index)
            if kinds is not None:
                picker.close(index)          # it takes no ordinary job: nobody waits for it
            if kinds == []:
                continue
            if not await self.can_work(worker, now):
                picker.close(index)
                continue
            if not await self.claim_for(picker, index, deferred):
                break
            await self.refresh_worker_state(worker)
        if deferred:
            log.info("workers saved ordinary capabilities for weaker available workers this tick: %s",
                     ", ".join(f"{slug}={capability}" for slug, capability in sorted(deferred)))

    async def can_work(self, worker: dict, now: datetime) -> bool:
        """Its model server, its image, its sleep and its paid lock, checked with fresh values."""
        if not await self.local_model_available(worker):
            return False
        if worker["status"] == "error" and (worker["last_error"] or "").startswith("image "):
            if not await self.image_usable(worker):
                return False
            await self.records.worker_set_status(worker["id"], "idle")    # the image was (re)built since
            worker["status"] = "idle"
        return awake(worker, now) and (worker["cost_class"] != "paid" or await self.paid_may_run(worker))

    async def image_usable(self, worker: dict) -> bool:
        """False once the worker says why on its page; a stale image is asked to be rebuilt."""
        problem = await self.image_problem(worker["image"])
        if not problem:
            return True
        if worker["status"] != "error" or problem != worker["last_error"]:
            await self.records.worker_set_status(worker["id"], "error", problem)
        if self._is_stale_adapter_problem(problem):
            await self.request_worker_rebuild(worker["image"])
        return False

    async def claim_for(self, picker: Picker, index: int, deferred: set[tuple[str, str]]) -> bool:
        """Fill the worker's free slots. False when the machine has no memory left for any job."""
        worker = picker.workers[index]
        free = worker["max_running"] - self.running_for(worker["id"])
        while free > 0 and self.busy() < self.settings.max_running:
            if not await self.image_usable(worker):
                picker.close(index)
                break
            if not self.memory_ok():
                return False
            offer = picker.offer(index)
            deferred.update((worker["slug"], c) for c in offer.deferred)
            job = None
            if offer.capabilities:
                job = await self.records.job_claim(worker["id"], offer.capabilities, busy=list(self.jobs))
            if not job and picker.questions_only(index):
                job = await self.records.job_claim(worker["id"], [CAPABILITY], kinds=["chat"], busy=list(self.jobs),
                                                   rivals=picker.rivals(index))
            if not job:
                break
            log.info("job %s claimed by %s", job["id"], worker["slug"])
            self.job_worker[job["id"]] = worker["id"]
            self.jobs[job["id"]] = asyncio.create_task(self.run_job(job, worker))
            free -= 1
        return True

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
