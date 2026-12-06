"""The dispatcher: reads worker files, claims jobs, and runs one container per job.

    loop:
      reload worker files that changed (at once on NOTIFY 'workers')
      return jobs with expired leases to ready
      run the git tasks the website asked for (check, clone, init)
      run the worker tasks the website asked for (test, login, logout)
      for each idle or working worker with free slots:
          if free memory < job cap + reserve: wait
          claim the next ready job matching its capabilities (SKIP LOCKED)
          if a job: prepare its workspace, start a container from the worker's image
      wait for NOTIFY city_dispatch, or 5 seconds

Git work runs in short-lived containers (city.projects.gittask), never in this
process, which holds the Docker socket. Files written by jobs are read with
O_NOFOLLOW and a size cap.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
from datetime import UTC, datetime
from pathlib import Path

from city.adapters.common import strip_ansi
from city.config import Settings
from city.dispatcher.docker import Docker, DockerError, Mount, RunSpec
from city.dispatcher.stats import SAMPLE_SECONDS, Sampler
from city.records import CHANNEL, Records
from city.workers.files import cap_status, file_status, scan

log = logging.getLogger("city.dispatcher")

HEARTBEAT = Path("/tmp/dispatcher-heartbeat")
REPORT_MAX_BYTES = 256 * 1024
LOG_TAIL_LINES = 200
TICK = 5.0
MAX_GIT_TASKS = 2
GIT_TIMEOUTS = {"check": 120, "clone": 1800, "init": 60, "prepare": 900, "collect": 300}
MAX_WORKER_TASKS = 2
WORKER_TASK_TIMEOUTS = {"test": 600, "login": 900}
LOGIN_DIR = "/login"
_SECRET_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]*)?|\b(sk|rk)-[A-Za-z0-9_-]{16,}")


def slugify(text: str, limit: int = 30) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].strip("-") or "job"


def job_branch(job: dict) -> str:
    return job.get("branch") or f"job/{job['id']}-{slugify(job['title'])}"


def mem_available_mb(meminfo: str = "/proc/meminfo") -> int | None:
    try:
        for line in Path(meminfo).read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def tail_lines(text: str, n: int = LOG_TAIL_LINES, max_chars: int = 40_000) -> str:
    lines = strip_ansi(text.replace("\r\n", "\n").replace("\r", "\n")).splitlines()
    return "\n".join(lines[-n:])[-max_chars:]


def parse_task_output(stdout: str, what: str = "the git container") -> tuple[bool, dict | None, str | None]:
    for line in reversed(stdout.splitlines()):
        if line.startswith("CITY-RESULT "):
            try:
                result = json.loads(line[len("CITY-RESULT "):])
            except ValueError:
                return False, None, "unreadable result"
            return (True, result, None) if isinstance(result, dict) else (False, None, "unreadable result")
        if line.startswith("CITY-ERROR "):
            return False, None, line[len("CITY-ERROR "):][:2000]
    return False, None, f"{what} gave no result"


def redact(text: str) -> str:
    """Login and test output is shown on the website: hide anything shaped like a token."""
    return _SECRET_RE.sub("[hidden]", text)


def reported_cost(data: dict | None) -> float | None:
    """The cost an adapter reported, in EUR, if it is a plain number."""
    value = (data or {}).get("cost_eur")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1_000_000:
        return float(value)
    return None


# ---------- files shared with job containers ----------

def write_file_safely(directory: Path, name: str, data: bytes) -> None:
    """Write directory/name without following a symlink a job may have planted."""
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        tmp = f".{name}.{secrets.token_hex(6)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=dfd)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    finally:
        os.close(dfd)


def read_file_safely(directory: Path, name: str, max_bytes: int) -> bytes | None:
    """A regular file only, no symlink, at most max_bytes; None if absent or refused."""
    try:
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        os.close(dfd)
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, max_bytes + 1)
        return None if len(data) > max_bytes else data
    finally:
        os.close(fd)
        os.close(dfd)


REPORT_TEXT_KEYS = ("outcome", "summary", "tests", "confidence", "model", "adapter", "worker", "error")


def clean_report(raw: bytes | None) -> dict | None:
    """The report a job wrote is untrusted: keep known keys, bounded sizes."""
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return {"outcome": "error", "error": "report.json is not valid JSON"}
    if not isinstance(data, dict):
        return {"outcome": "error", "error": "report.json is not an object"}
    out: dict = {}
    for k in REPORT_TEXT_KEYS:
        if isinstance(data.get(k), (str, int, float)):
            out[k] = str(data[k])[:20_000]
    for k in ("exit_code", "duration_s", "commits", "cost_eur"):
        if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool):
            out[k] = data[k]
    if isinstance(data.get("questions"), list):
        out["questions"] = [str(q)[:1000] for q in data["questions"][:20]]
    return out


# ---------- the dispatcher ----------

class Dispatcher:
    def __init__(self, settings: Settings, records: Records, docker: Docker, dsn: str | None = None):
        self.settings = settings
        self.records = records
        self.docker = docker
        self.dsn = dsn
        self.wake = asyncio.Event()
        self.jobs: dict[int, asyncio.Task] = {}          # job id -> its run
        self.job_worker: dict[int, int] = {}             # job id -> worker id
        self.git_tasks: dict[int, asyncio.Task] = {}
        self.worker_tasks: dict[int, asyncio.Task] = {}
        self._fingerprint: tuple | None = None
        self._last_scan = 0.0
        self._force_sync = False
        self._warned: set[str] = set()
        self._images_seen: dict[str, float] = {}         # image -> when it was last found
        self.projects_root = Path(settings.projects_dir)

    def net(self, name: str) -> str:
        return "none" if name == "none" else f"{self.settings.compose_project}_{name}"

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
        if not self.settings.allow_paid_workers and await self.records.paid_lock():
            # Turning the setting off closes the first lock for good: PAID must be typed again.
            log.info("allow_paid_workers is false: the typed PAID confirmation was cleared")

    async def run(self, stop: asyncio.Event) -> None:
        self.projects_root.mkdir(mode=0o770, exist_ok=True)
        await self.recover()
        listener = asyncio.create_task(self.listen()) if self.dsn else None
        sampler = asyncio.create_task(self.sample_stats()) if self.docker is not None else None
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
            for t in (listener, sampler):
                if t:
                    t.cancel()
            for t in list(self.jobs.values()) + list(self.git_tasks.values()) + list(self.worker_tasks.values()):
                t.cancel()

    async def sample_stats(self) -> None:
        """The Status page's numbers, every minute. Never stops the dispatcher."""
        sampler = Sampler(self.docker, self.projects_root)
        failing = False
        while True:
            try:
                await self.records.stats_save(await sampler.snapshot())
                failing = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not failing:
                    log.warning("status sample failed: %s: %s", type(exc).__name__, exc)
                failing = True
            await asyncio.sleep(SAMPLE_SECONDS)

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

    async def tick(self) -> None:
        await self.sync_workers()
        for job_id in await self.records.jobs_requeue_expired():
            if job_id not in self.jobs:
                log.info("job %s: lease expired, back to ready", job_id)
        await self.start_git_tasks()
        await self.start_worker_tasks()
        await self.start_jobs()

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

    async def start_jobs(self) -> None:
        now = datetime.now(UTC)
        for w in await self.records.workers_list():
            if w["status"] == "error" and (w["last_error"] or "").startswith("image "):
                if not await self.image_ready(w["image"]):
                    continue
                await self.records.worker_set_status(w["id"], "idle")    # the image was built since
                w["status"] = "idle"
            if w["status"] not in ("idle", "working") or w["available_at"] > now:
                continue
            if w["cost_class"] == "paid" and not await self.paid_may_run(w):
                continue
            free = w["max_running"] - self.running_for(w["id"])
            while free > 0 and len(self.jobs) < self.settings.max_running:
                if not await self.image_ready(w["image"]):
                    await self.records.worker_set_status(
                        w["id"], "error", f"image {w['image']} is not built: docker compose --profile workers build")
                    break
                if not self.memory_ok():
                    return
                job = await self.records.job_claim(w["id"], list(w["capabilities"]))
                if not job:
                    break
                log.info("job %s claimed by %s", job["id"], w["slug"])
                self.job_worker[job["id"]] = w["id"]
                self.jobs[job["id"]] = asyncio.create_task(self.run_job(job, w))
                free -= 1
            await self.refresh_worker_state(w)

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
        try:
            await self._run_job(job, worker)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("job %s: dispatcher error", job_id)
            await self.records.job_finish(job_id, "failed", error=f"dispatcher error: {type(exc).__name__}: {exc}"[:2000])
        finally:
            self.jobs.pop(job_id, None)
            self.job_worker.pop(job_id, None)
            w = next((x for x in await self.records.workers_list() if x["id"] == worker["id"]), None)
            if w:
                await self.refresh_worker_state(w)
            self.wake.set()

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
        }, pdir, network=bool(project["repo_url"]))
        if not ok:
            await self.records.job_finish(job_id, "failed", error=f"could not prepare the workspace: {res}")
            return
        base = res.get("base_commit") or job.get("base_commit")
        if res.get("created"):
            await self.records.job_prepared(job_id, branch, base, res["workdir"])
            if res.get("dependencies_merged"):
                await self.records.event(job_id, worker["id"], "dependencies merged",
                                         {"branches": res["dependencies_merged"]})
        logs_dir = pdir / "logs" / str(job_id)
        work_dir = pdir / "work" / str(job_id)
        task = {
            "id": job_id, "project": project["name"], "title": job["title"], "goal": job["goal"],
            "context": job["context"], "done_criteria": job["done_criteria"], "capability": job["capability"],
            "branch": branch, "base_commit": base, "attempt": job["attempts"],
            "handoff_count": job["handoff_count"], "planner_feedback": job.get("planner_feedback"),
        }
        write_file_safely(logs_dir, "job.json", json.dumps(task, indent=2).encode())

        # 2. The job container.
        minutes = int(cfg.get("limits", {}).get("job_minutes", 60))
        env, volumes = self.worker_env(worker)
        env.update({"CITY_JOB_ID": str(job_id), "CITY_JOB_MINUTES": str(minutes)})
        await self.ensure_volumes(worker, volumes)
        spec = RunSpec(
            image=worker["image"],
            env=env,
            mounts=[Mount(str(work_dir), "/work"), Mount(str(logs_dir), "/logs")],
            volumes=volumes,
            network=self.net(cfg.get("network", "none")),
            memory_mb=self.settings.job_memory_mb,
            tmpfs_mb=512,
            workdir="/work",
            labels={"city.role": "job", "city.job": str(job_id), "city.worker": worker["slug"],
                    "city.project": project["name"]},
        )
        name = f"city-job-{job_id}-{job['attempts']}-{secrets.token_hex(3)}"
        cid = await self.docker.create(name, spec.to_api())
        try:
            await self.docker.start(cid)
            await self.records.job_started(job_id, cid)
            await self.records.event(job_id, worker["id"], "started", {"container": name, "image": worker["image"]})
            log.info("job %s: container %s started", job_id, name)
            code, timed_out, cancelled = await self.watch(job_id, cid, minutes)
            info = await self.docker.inspect(cid) or {}
            oom = bool(info.get("State", {}).get("OOMKilled"))
            stdout, stderr = await self.docker.logs(cid, tail=LOG_TAIL_LINES * 2)
        finally:
            await self.docker.remove(cid)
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
        if cancelled:
            await self.records.job_renew_lease(job_id, log_tail)
            await self.records.event(job_id, worker["id"], "stopped", {"reason": "cancelled"})
            return
        if report is not None and not timed_out:
            report.update({"exit_code": code, "oom_killed": oom, "verified": verified})
            await self.records.job_finish(job_id, "in_review", report=report, log_tail=log_tail)
            await self.records.event(job_id, worker["id"], "report", {
                "outcome": report.get("outcome"), "exit_code": code,
                "commits": (verified or {}).get("commits"), "files": len((verified or {}).get("files") or []),
            })
            log.info("job %s: report written (%s), in review", job_id, report.get("outcome"))
            return
        if timed_out:
            error = f"stopped after its {minutes}-minute time limit"
        elif oom:
            error = f"the container ran out of memory ({self.settings.job_memory_mb} MB) and wrote no report"
        else:
            error = f"the container exited with code {code} without writing a report"
        await self.records.job_finish(job_id, "failed", report={"verified": verified} if verified else None,
                                      log_tail=log_tail, error=error)
        await self.records.event(job_id, worker["id"], "failed", {"error": error, "exit_code": code})
        log.info("job %s failed: %s", job_id, error)

    async def watch(self, job_id: int, cid: str, minutes: int) -> tuple[int, bool, bool]:
        """Wait for the container; renew the lease and save the log tail every 15 s.
        Returns (exit code, timed out, cancelled)."""
        deadline = time.monotonic() + minutes * 60
        waiter = asyncio.create_task(self.docker.wait(cid))
        timed_out = cancelled = False
        try:
            while True:
                done, _ = await asyncio.wait({waiter}, timeout=15)
                if done:
                    return waiter.result(), timed_out, cancelled
                try:
                    out, err = await self.docker.logs(cid, tail=60)
                    status = await self.records.job_renew_lease(job_id, tail_lines(out + err, 60))
                except (DockerError, OSError) as exc:
                    log.warning("job %s: could not renew the lease: %s", job_id, exc)
                    continue
                if status != "claimed" and not cancelled:
                    log.info("job %s was %s: stopping its container", job_id, status)
                    cancelled = True
                    await self.docker.kill(cid)
                elif time.monotonic() > deadline and not timed_out:
                    timed_out = True
                    await self.docker.kill(cid)
        finally:
            if not waiter.done():
                waiter.cancel()

    # ----- worker tasks: test, login, logout -----

    async def start_worker_tasks(self) -> None:
        while len(self.worker_tasks) < MAX_WORKER_TASKS:
            task = await self.records.wtask_claim()
            if not task:
                return
            self.worker_tasks[task["id"]] = asyncio.create_task(self.run_worker_task(task))

    async def run_worker_task(self, task: dict) -> None:
        tid = task["id"]
        try:
            await self._run_worker_task(task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("worker task %s failed", tid)
            await self.records.wtask_finish(tid, False, "", None, f"{type(exc).__name__}: {exc}"[:1000])
        finally:
            self.worker_tasks.pop(tid, None)

    async def _run_worker_task(self, task: dict) -> None:
        tid, kind = task["id"], task["kind"]
        w = await self.records.worker_get(task["worker_id"])

        async def refuse(message: str) -> None:
            await self.records.wtask_finish(tid, False, "", None, message)
            log.info("worker task %s (%s) refused: %s", tid, kind, message)

        if w is None:
            return await refuse("unknown worker")
        cfg = w["config"] or {}
        if w["status"] == "removed" and kind != "logout":        # Remove may also delete the saved login
            return await refuse("the worker's file was removed")
        if kind == "logout":
            if not cfg.get("login"):
                return await refuse("this worker has no saved login")
            if self.running_for(w["id"]):
                return await refuse("a job of this worker is running: disable the worker and wait for it to end")
            try:
                removed = await self.docker.volume_remove(self.login_volume(w["slug"]))
            except DockerError as exc:
                return await refuse(f"the saved login is in use: {exc}")
            await self.records.wtask_finish(tid, True, "", {"removed": removed}, None)
            log.info("worker %s: saved login %s", w["slug"], "deleted" if removed else "was already absent")
            return
        if w["status"] == "locked":
            return await refuse(w["last_error"] or "Paid worker, locked")      # not even a test may run
        if cfg.get("errors"):
            return await refuse("fix the worker file first: " + "; ".join(cfg["errors"]))
        if kind == "login" and not cfg.get("login"):
            return await refuse("this worker needs no login")
        if not await self.image_ready(w["image"]):
            return await refuse(f"image {w['image']} is not built: docker compose --profile workers build")
        if w["cost_class"] == "paid" and not await self.paid_may_run(w):
            return await refuse("Paid worker: locked, busy, or over its monthly cap")
        if kind == "test" and not self.memory_ok():
            return await refuse("not enough free memory for a test container right now: try again later")

        env, volumes = self.worker_env(w)
        await self.ensure_volumes(w, volumes)
        if kind == "test":
            env["CITY_LOGS"] = "/tmp/logs"
            rs = RunSpec(image=w["image"], cmd=["test"], env=env, network=self.net(cfg.get("network", "none")),
                         memory_mb=self.settings.job_memory_mb, tmpfs_mb=512, volumes=volumes,
                         labels={"city.role": "test", "city.worker": w["slug"]})
        else:
            env["CITY_LOGS"] = "/tmp/logs"
            rs = RunSpec(image=w["image"], cmd=["login"], env=env, network=self.net("egress"), memory_mb=512,
                         volumes=volumes, labels={"city.role": "login", "city.worker": w["slug"]})
        timeout = WORKER_TASK_TIMEOUTS[kind]
        cid = await self.docker.create(f"city-{kind}-{w['slug']}-{secrets.token_hex(3)}", rs.to_api())
        if w["cost_class"] == "paid":
            self.job_worker[-tid] = w["id"]          # counts as the paid worker's one run meanwhile
        cancelled = timed_out = False
        try:
            await self.docker.start(cid)
            log.info("worker %s: %s container started", w["slug"], kind)
            waiter = asyncio.create_task(self.docker.wait(cid))
            deadline = time.monotonic() + timeout
            while True:
                done, _ = await asyncio.wait({waiter}, timeout=1.0)
                if done:
                    break
                out, err = await self.docker.logs(cid, tail=200)
                status = await self.records.wtask_output(tid, redact(tail_lines(out + err, 60)))
                if status == "cancelled" and not cancelled:
                    cancelled = True
                    await self.docker.kill(cid)
                elif time.monotonic() > deadline and not timed_out:
                    timed_out = True
                    await self.docker.kill(cid)
            stdout, stderr = await self.docker.logs(cid)
        finally:
            await self.docker.remove(cid)
            self.job_worker.pop(-tid, None)
        shown = redact(tail_lines(stdout + ("\n" + stderr if stderr.strip() else ""), 80))
        ok, result, error = parse_task_output(stdout, f"the {kind} container")
        if w["cost_class"] == "paid":
            await self.record_spend(w, result, task_id=tid)
        if timed_out:
            ok, error = False, f"stopped after {timeout // 60} minutes"
        elif cancelled:
            ok, error = False, "cancelled from the website"
        elif ok and result.get("ok") is False:
            ok, error = False, str(result.get("error") or f"the {kind} failed")[:2000]
        await self.records.wtask_finish(tid, ok, shown, result, None if ok else error)
        log.info("worker %s: %s %s", w["slug"], kind, "passed" if ok else f"failed: {error}")

    # ----- git tasks -----

    async def git(self, op: str, spec: dict, pdir: Path | None, *, network: bool,
                  on_progress=None) -> tuple[bool, dict | str, str]:
        """Run one git operation in a short-lived container. Returns (ok, result or error, progress)."""
        task = {"op": op, **spec}
        mounts = []
        if pdir is not None:
            pdir.mkdir(mode=0o770, exist_ok=True)
            task["project_dir"] = str(pdir)
            mounts.append(Mount(str(pdir), str(pdir)))
        rs = RunSpec(
            image=self.settings.git_image,
            cmd=["python", "-m", "city.projects.gittask"],
            env={"CITY_TASK": json.dumps(task), "HOME": "/tmp", "CITY_PROJECTS_DIR": str(self.projects_root)},
            mounts=mounts,
            network=self.net("egress") if network else "none",
            memory_mb=512,
            labels={"city.role": "git", "city.op": op},
        )
        cid = await self.docker.create(f"city-git-{op}-{secrets.token_hex(4)}", rs.to_api())
        try:
            await self.docker.start(cid)
            waiter = asyncio.create_task(self.docker.wait(cid))
            deadline = time.monotonic() + GIT_TIMEOUTS.get(op, 600)
            while True:
                done, _ = await asyncio.wait({waiter}, timeout=1.0)
                if done:
                    break
                if on_progress:
                    _, err = await self.docker.logs(cid, tail=200)
                    await on_progress(tail_lines(err, 30))
                if time.monotonic() > deadline:
                    await self.docker.kill(cid)
                    await waiter
                    return False, f"git {op} took longer than {GIT_TIMEOUTS.get(op)} s", ""
            stdout, stderr = await self.docker.logs(cid)
        finally:
            await self.docker.remove(cid)
        ok, result, error = parse_task_output(stdout)
        return ok, (result if ok else error), tail_lines(stderr, 30)

    async def delete_project_folder(self, name: str) -> tuple[bool, str]:
        """Remove a deleted project's folder, unless a new project took the name meanwhile."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
            return False, "invalid project name"
        if await self.records.project_by_name(name):
            return False, f"a project named {name} exists again: its folder is kept"
        target = self.projects_root / name
        if not target.exists():
            return True, "no folder to remove"
        if target.is_symlink() or target.resolve().parent != self.projects_root.resolve():
            return False, "refusing to remove a path outside the projects folder"
        await asyncio.to_thread(shutil.rmtree, target)    # fd-based: never follows symlinks
        log.info("project folder %s removed", target)
        return True, f"removed {target}"

    async def start_git_tasks(self) -> None:
        while len(self.git_tasks) < MAX_GIT_TASKS:
            task = await self.records.task_claim()
            if not task:
                return
            self.git_tasks[task["id"]] = asyncio.create_task(self.run_git_task(task))

    async def run_git_task(self, task: dict) -> None:
        tid = task["id"]
        try:
            await self._run_git_task(task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("git task %s failed", tid)
            await self.records.task_finish(tid, False, "", None, f"{type(exc).__name__}: {exc}"[:1000])
            if task["project_id"] and task["kind"] in ("clone", "init"):
                await self.records.project_set_repo(task["project_id"], "failed")
        finally:
            self.git_tasks.pop(tid, None)

    async def _run_git_task(self, task: dict) -> None:
        tid, kind, args = task["id"], task["kind"], task["args"]
        hosts = self.settings.git_hosts
        last = [0.0]

        async def progress(text: str) -> None:
            if time.monotonic() - last[0] >= 1.0:
                last[0] = time.monotonic()
                await self.records.task_output(tid, text)

        if kind == "check":
            ok, res, out = await self.git("check", {"url": args.get("url", ""), "allowed_hosts": hosts}, None,
                                          network=True)
            await self.records.task_finish(tid, ok, out, res if ok else None, None if ok else str(res))
            return

        if kind == "delete":
            ok, msg = await self.delete_project_folder(str(args.get("name", "")))
            await self.records.task_finish(tid, ok, msg, None, None if ok else msg)
            return

        project = await self.records.project_get(task["project_id"]) if task["project_id"] else None
        if project is None:
            await self.records.task_finish(tid, False, "", None, "the project no longer exists")
            return
        pdir = self.projects_root / project["name"]
        if kind == "clone":
            ok, res, out = await self.git("clone", {"url": project["repo_url"], "allowed_hosts": hosts,
                                                    "branch": args.get("branch")},
                                          pdir, network=True, on_progress=progress)
        else:
            ok, res, out = await self.git("init", {"branch": args.get("branch") or "main"}, pdir, network=False)
        await self.records.task_finish(tid, ok, out, res if ok else None, None if ok else str(res))
        await self.records.project_set_repo(project["id"], "ready" if ok else "failed",
                                            res.get("default_branch") if ok else None)
        log.info("project %s: %s %s", project["name"], kind, "done" if ok else f"failed: {res}")
        self.wake.set()
