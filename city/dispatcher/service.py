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
import re
import secrets
import shutil
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
from psycopg_pool import PoolTimeout

from city import audits
from city.adapters.common import code_hash, strip_ansi
from city.config import DEFAULT_SETTINGS_PATH, Settings, apply_overrides
from city.dispatcher import deps
from city.dispatcher import cleanup as job_cleanup
from city.dispatcher.ideas import idea_due, idea_job
from city.dispatcher.docker import Docker, DockerError, Mount, RunSpec
from city.dispatcher.live import LIVE_SECONDS, LOG_SECONDS, MINUTE, LiveSampler, service_of, worker_color
from city.dispatcher.previews import PreviewError, build_tree, remove_preview, run_preview
from city.dispatcher.quota import CHECK_FIRST, SOURCES, parse_utc, wake_time
from city.dispatcher.stats import SAMPLE_SECONDS, Sampler
from city.dispatcher.settings_watch import settings_diff
from city.projects import credentials
from city.records import CHANNEL, Records
from city.workers.files import WORKER_REBUILD_KEY, cap_status, file_status, image_repo_name, scan
from city.web.admin_notes import extract as extract_admin_notes

log = logging.getLogger("city.dispatcher")

HEARTBEAT = Path("/tmp/dispatcher-heartbeat")
REPORT_MAX_BYTES = 256 * 1024
LOG_TAIL_LINES = 200
TICK = 5.0
MAX_GIT_TASKS = 2
GIT_TIMEOUTS = {"check": 120, "clone": 1800, "init": 60, "prepare": 900, "collect": 300, "export": 600, "push": 900,
                "publish": 900, "pushcheck": 300, "release": 900, "forget": 120}
CREDENTIAL_CHECKS_KEY = "credential_checks"      # city_state: {project id: the last check of its credential}
CREDENTIAL_CHECK_HOUR = 3                        # UTC: the nightly check starts at this hour
LEASE_BEAT_SECONDS = 60
REPO_WRITERS = {"prepare", "collect", "release", "forget"}    # git tasks that write in <project>/repo
REVIEW_CHECK_SECONDS = 60                       # how often the dispatcher looks for jobs to review
SETTINGS_WATCH_SECONDS = 60                     # refresh saved settings overrides once a minute
ADMIN_NOTES_WATCH_SECONDS = 60
DEPS_PRUNE_SECONDS = 3600
WATCHDOG_CLEANUP_KEY = "watchdog_cleanup_now"
MAX_WORKER_TASKS = 2
WORKER_TASK_TIMEOUTS = {"test": 600, "login": 900}
CREDENTIAL_TARGET = "/run/city-git/credential.json"   # where a git container finds its credential
ADAPTER_CODE = code_hash()          # the city's adapter code: a worker image must carry the same
PROBE_SECONDS = 60                  # the adapter code check of an image (python -m city.adapters version)
PROBE_RETRY_SECONDS = 600           # a check that could not tell is tried again after this long
IMAGE_CHECK_SECONDS = 60
WAKE_CHECK = "dispatcher: wake-up check"      # requested_by of the test sent after a quota back-off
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


async def reload_settings(base: Settings, records) -> Settings:
    """Apply database overrides to startup settings, validating editable values."""
    return apply_overrides(base, await records.settings_overrides())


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


def remove_file_safely(directory: Path, name: str) -> None:
    """Remove directory/name (a planted symlink is removed itself, never its target)."""
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass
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


REPORT_TEXT_KEYS = ("outcome", "summary", "tests", "confidence", "model", "adapter", "worker", "error", "handoff")
REPORT_CHOICES = {"handoff_reason": ("time", "tokens", "stop"), "handoff_by": ("model", "city")}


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
    for k in ("exit_code", "duration_s", "commits", "run_commits", "cost_eur", "tokens_used"):
        if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool):
            out[k] = data[k]
    for k, choices in REPORT_CHOICES.items():
        if data.get(k) in choices:
            out[k] = data[k]
    if isinstance(data.get("questions"), list):
        out["questions"] = [str(q)[:1000] for q in data["questions"][:20]]
    if data.get("quota") is True:
        out["quota"] = True
        reset = parse_utc(data.get("resets_at"))
        out["resets_at"] = reset.isoformat(timespec="seconds") if reset else None
        if isinstance(data.get("quota_message"), str):
            out["quota_message"] = data["quota_message"][:500]
    if data.get("unreachable") is True:
        out["unreachable"] = True
        if isinstance(data.get("unreachable_message"), str):
            out["unreachable_message"] = data["unreachable_message"][:300]
    return out


# ---------- the dispatcher ----------


def publish_candidate(live: dict | None, self_deploy: dict | None) -> tuple[str | None, str | None]:
    """(commit, since when it runs) for self-publish: the newest of the last patch run that rolled
    out city-app (state live_commit, any trigger) and the last good self-deploy."""
    options = []
    if live and live.get("commit") and live.get("at"):
        options.append((str(live["at"]), live["commit"]))
    if self_deploy and self_deploy.get("deployed") and self_deploy.get("at") and \
            self_deploy.get("result") in ("ok", "nothing"):
        options.append((str(self_deploy["at"]), self_deploy["deployed"]))
    if not options:
        return None, None
    at, commit = max(options)
    return commit, at



def ready_since(job: dict) -> datetime:
    """When a job in review became the planner's to take: its last news, or the end of its wait
    for a pre-review that never came."""
    waited = job.get("pre_review") or {}
    if waited.get("status") == "pending" and waited.get("filed"):
        return max(job["updated_at"], datetime.fromisoformat(waited["filed"]) + timedelta(hours=6))
    return job["updated_at"]


def fit_issues(issues: list[dict], limit: int = 100_000) -> str:
    """The issues as JSON for the run's environment: one variable holds at most 128 KB on Linux."""
    def cut(value, n: int):
        if isinstance(value, str):
            return value if len(value) <= n else value[:n] + "\n... (cut: read the rest on GitHub)"
        if isinstance(value, list):
            return [cut(v, n) for v in value]
        return {k: cut(v, n) for k, v in value.items()} if isinstance(value, dict) else value
    text = json.dumps(issues, ensure_ascii=False)
    for n in (20_000, 6_000, 2_000, 500):
        if len(text.encode()) <= limit:
            break
        text = json.dumps(cut(issues, n), ensure_ascii=False)
    return text


class Dispatcher:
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

    async def deliver_signin_code(self, tid: int, cid: str) -> bool:
        """A sign-in code the admin pasted on the Workers page (an adapter whose login
        reads one, such as antigravity): written to /tmp/signin-code in the running
        login container, where the adapter types it into the CLI. True once sent."""
        key = f"signin_code:{tid}"
        try:
            pending = await self.records.state_get(key)
            code = str((pending or {}).get("code") or "")
            if not code:
                return False
            await self.records.state_set(key, {})
            await self.docker.exec_run(cid, ["python3", "-c", "import sys; open('/tmp/signin-code', 'w').write(sys.argv[1])",
                                             code], timeout=30)
            log.info("worker task %s: sign-in code delivered to the login container", tid)
            return True
        except Exception as exc:  # noqa: BLE001 - the login goes on; the admin may paste again
            log.warning("worker task %s: could not deliver the sign-in code: %s", tid, exc)
            return False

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

    async def watch_settings(self) -> None:
        """Refresh editable overrides and record settings.toml changes for review."""
        while True:
            try:
                try:
                    self.settings = await reload_settings(self.base_settings, self.records)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a bad override must not stop file watching
                    log.warning("settings override reload failed: %s: %s", type(exc).__name__, exc)
                previous = await self.records.state_get("settings_watch")
                previous = {k: v for k, v in (previous or {}).items() if k != "at"}
                try:
                    content = Path(self.settings_path).read_bytes()
                except OSError:
                    current = {**previous, "read_error": True}
                    entry = None if previous.get("read_error") else {
                        "at": datetime.now(UTC).isoformat(), "changed_keys": ["<read error>"], "alert": True,
                        "error": "settings.toml could not be read"}
                else:
                    current, entry = settings_diff(previous or None, content)
                if entry:
                    entries = await self.records.state_get("settings_changes") or {}
                    history = entries.get("entries", [])
                    history = ([entry] + [e for e in history if isinstance(e, dict)])[:50]
                    await self.records.state_set("settings_changes", {"entries": history})
                    log.warning("settings.toml changed%s: %s", " (alert)" if entry.get("alert") else "",
                                ", ".join(entry.get("changed_keys", [])))
                    if entry.get("alert"):
                        from city.notify_push import push_all
                        await push_all(self.records, "Security alert", "A sensitive settings change was detected",
                                       "/city/security")
                await self.records.state_set("settings_watch", current)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - watching must not stop dispatch
                log.warning("settings.toml watch failed: %s: %s", type(exc).__name__, exc)
            await asyncio.sleep(SETTINGS_WATCH_SECONDS)

    async def read_admin_notes(self) -> None:
        """Refresh the database copy of the planner's admin section once."""
        path = self.projects_root / "CLAUDE.md"
        try:
            try:
                stat_result = path.stat()
                content = path.read_text(encoding="utf-8")
                mtime = datetime.fromtimestamp(stat_result.st_mtime, UTC).isoformat()
            except FileNotFoundError:
                content, mtime = "", None
            section = extract_admin_notes(content)
            previous = await self.records.state_get("admin_notes")
            if previous is None or previous.get("section") != section:
                await self.records.state_set("admin_notes", {"section": section, "mtime": mtime})
        except Exception as exc:  # noqa: BLE001 - notes must never stop dispatch
            self.warn_once("admin_notes_watch", "admin notes watch failed: %s: %s", type(exc).__name__, exc)

    async def watch_admin_notes(self) -> None:
        while True:
            await self.read_admin_notes()
            await asyncio.sleep(ADMIN_NOTES_WATCH_SECONDS)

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

    def live_state(self) -> dict:
        return {"running": len(self.jobs), "previews": sorted(self.previews), "max_running": self.settings.max_running,
                "waiting_memory": "memory" in self._warned}

    async def sample_live(self) -> None:
        """The City page's live state, every LIVE_SECONDS. Never stops the dispatcher."""
        try:
            prev = await self.records.live_get() or {}
        except Exception:  # noqa: BLE001
            prev = {}
        sampler = LiveSampler(self.docker, self.settings.compose_project, prev.get("known"),
                              output_at=self.output_at.get)
        for svc, entry in (prev.get("services") or {}).items():
            if isinstance(entry, dict) and entry.get("down_since"):
                sampler.down_since[svc] = float(entry["down_since"])
        last_logs = last_prune = time.monotonic() - 3600
        last_minute = time.monotonic()
        failing = False
        while True:
            started = time.monotonic()
            try:
                snap = await sampler.snapshot()
                snap["dispatcher"] = self.live_state()
                await self.records.live_save("live", snap)
                if started - last_logs >= LOG_SECONDS:
                    last_logs = started
                    await self.records.live_save("live_logs", await sampler.service_logs(snap))
                if started - last_minute >= MINUTE:
                    last_minute = started
                    at = datetime.now(UTC).replace(second=0, microsecond=0)
                    await self.records.live_minutes_add(await self.worker_minutes(sampler.minute_rows(at), at))
                if started - last_prune >= 3600:
                    last_prune = started
                    await self.records.live_minutes_prune()
                    await self.prune_previews()
                failing = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not failing:
                    log.warning("live sample failed: %s: %s", type(exc).__name__, exc)
                failing = True
            await asyncio.sleep(max(0.2, LIVE_SECONDS - (time.monotonic() - started)))

    async def worker_minutes(self, rows: list[tuple], at: datetime) -> list[tuple]:
        """Every worker gets a minute row with its state (the sampler only sees the
        ones with a running container)."""
        traffic = {r[2]: r for r in rows if r[1] == "worker"}
        out = [r for r in rows if r[1] != "worker"]
        for w in await self.records.workers_list(include_removed=False):
            color = worker_color(w["status"], w.get("running") or 0)
            r = traffic.get(w["slug"])
            out.append((at, "worker", w["slug"], color, r[4] if r else 0.0, r[5] if r else 0.0,
                        r[6] if r else None, r[7] if r else None))
        return out

    def clean_log(self, text: str, n: int = 80) -> str:
        return redact(tail_lines(strip_ansi(text), n))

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

    async def clean_up(self) -> None:
        for run in (self.run_watchdog_cleanup, self.prune_deps, self.prune_workspaces, self.prune_jobs,
                    self.prune_history):
            await self.step(run.__name__, run)

    async def prune_history(self) -> None:
        if time.monotonic() - self._history_pruned < 6 * DEPS_PRUNE_SECONDS:
            return
        self._history_pruned = time.monotonic()
        removed = {k: n for k, n in (await self.records.history_prune()).items() if n}
        if removed:
            log.info("old history rows removed: %s", removed)

    async def file_ideas(self) -> None:
        """File each enabled project's daily report-only idea job when due."""
        if time.monotonic() - self._ideas_checked < 60:
            return
        self._ideas_checked = time.monotonic()
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        cap = getattr(self.settings, "ideas_max_open", 7)
        for project in await self.records.project_list(include_archived=False):
            if not project.get("ideas_enabled"):
                continue
            created_today = await self.records.idea_count_today(project["id"], day_start, day_end)
            if not idea_due(project, now, created_today):
                continue
            topics = project.get("ideas_topics") or []
            for _ in range(project.get("ideas_per_day", 1)):
                if await self.records.ideas_open_count() >= cap:
                    log.info("daily ideas: %d ideas already open (ideas_max_open), none filed", cap)
                    return
                if topics:
                    fields = []
                    for topic in topics:
                        previous, open_jobs = await self.records.idea_context(project["id"], topic)
                        fields.append(idea_job(project, now, previous, open_jobs, topic))
                else:
                    previous, open_jobs = await self.records.idea_context(project["id"])
                    fields = [idea_job(project, now, previous, open_jobs)]
                job_id = await self.records.idea_create_once(
                    project["id"], fields, day_start, day_end, bool(topics)
                )
                if job_id is None:
                    break
                log.info("project %s: daily idea job %s filed", project["name"], job_id)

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

    async def prune_deps(self) -> None:
        if time.monotonic() - self._deps_pruned < DEPS_PRUNE_SECONDS:
            return
        self._deps_pruned = time.monotonic()
        root = Path(self.settings.deps_dir)
        if not root.is_dir():
            return
        names = {p["name"] for p in await self.records.project_list()}
        removed = await asyncio.to_thread(deps.prune_gone, root, names)
        for name in names:
            removed += await asyncio.to_thread(deps.prune_project, root / name, self.settings.deps_keep,
                                               deps.busy_keys(self, name))
        if removed:
            log.info("dependency installs removed: %s", ", ".join(removed))

    async def prune_workspaces(self) -> None:
        """An accepted or cancelled job needs its clone no more (its branch is in
        <project>/repo): gone within a minute. Its logs stay until prune_jobs."""
        if time.monotonic() - self._workspaces_pruned < 60:
            return
        self._workspaces_pruned = time.monotonic()
        root = Path(self.settings.projects_dir)
        found = await asyncio.to_thread(job_cleanup.workspaces, root)
        ids = [i for i in found if i not in self.jobs and i not in self._workspaces_kept]
        by_project: dict[Path, list[dict]] = {}
        for job in await self.records.jobs_closed(ids) if ids else []:
            by_project.setdefault(found[job["id"]].parent.parent, []).append(job)
        for pdir, jobs in by_project.items():
            # In a git container, which first makes sure the job's commits are in the repository.
            ok, res, _ = await self.git("release", {"jobs": jobs}, pdir, network=False)
            kept = res.get("kept") or {} if ok else {str(j["id"]): res for j in jobs}
            for job_id, why in kept.items():
                self._workspaces_kept.add(int(job_id))          # logged once, not every minute
                log.warning("job %s: its workspace stays: %s", job_id, why)
            if ok and res.get("removed"):
                log.info("closed jobs, workspaces removed: %s", res["removed"])

    async def prune_jobs(self, *, force: bool = False) -> None:
        if not force and time.monotonic() - self._jobs_pruned < DEPS_PRUNE_SECONDS:
            return
        self._jobs_pruned = time.monotonic()
        root = Path(self.settings.projects_dir)
        if not root.is_dir():
            return
        removed_archive = await asyncio.to_thread(job_cleanup.prune_archive, root, self.settings.jobs_archive_days)
        if self.settings.jobs_cleanup_days == 0:
            if removed_archive:
                log.info("job archive lines pruned: %s", removed_archive)
            return
        jobs = await self.records.job_list(limit=1_000_000)
        candidates = job_cleanup.select_jobs(jobs, self.settings.jobs_cleanup_days)
        deleted, forget = [], {}
        for job in candidates:
            # A concurrent state change to claimed means its workspace is live; recheck it.
            current = await self.records.job_get(job["id"])
            if not current or current.get("status") == "claimed":
                continue
            if current.get("status") not in job_cleanup.DONE:
                continue
            try:
                await asyncio.to_thread(job_cleanup.append_archive, root, current)
                if await self.records.job_delete(current["id"]):
                    deleted.append(str(current["id"]))
                    forget.setdefault(current["project_id"], []).append(current["id"])
                    files = await asyncio.to_thread(job_cleanup.remove_job_files, root, current)
                    for path in files:
                        log.info("job %s cleanup removed %s", current["id"], path)
            except (OSError, ValueError) as exc:
                log.warning("job %s cleanup skipped: %s", current["id"], exc)
        for project_id, ids in forget.items():
            project = await self.records.project_get(project_id)
            if not project or project.get("repo_state") != "ready":
                continue
            ok, res, _ = await self.git("forget", {"jobs": ids, "default_branch": project["default_branch"] or "main"},
                                        self.projects_root / project["name"], network=False)
            log.info("merged branches of deleted jobs in %s: %s", project["name"], res.get("removed") if ok else res)
        if deleted or removed_archive:
            log.info("finished jobs removed: %s; archive lines pruned: %s", ", ".join(deleted) or "none",
                     removed_archive)

    async def run_watchdog_cleanup(self) -> None:
        request = await self.records.state_get(WATCHDOG_CLEANUP_KEY)
        if not request or not request.get("requested"):
            return
        log.info("running requested disk cleanup")
        await self.prune_jobs(force=True)
        await self.prune_previews()
        await self.records.state_delete(WATCHDOG_CLEANUP_KEY)
        log.info("requested disk cleanup finished")

    # ----- automatic reviews -----

    async def planner_container(self) -> str | None:
        found = await self.docker.service_containers(self.settings.compose_project, "planner")
        return found[0]["Id"] if found else None

    async def pre_reviews(self) -> None:
        """Worker pre-reviews (city/dispatcher/prereview.py), once a minute."""
        if time.monotonic() - getattr(self, "_prereview_checked", 0.0) < 60:
            return
        self._prereview_checked = time.monotonic()
        try:
            from city.dispatcher import prereview
            await prereview.step(self.records, log)
        except Exception:                        # noqa: BLE001 - never stops the dispatcher
            log.exception("pre-review step failed")
        try:
            from city import chat
            await chat.step(self.records, log)
        except Exception:                        # noqa: BLE001
            log.exception("chat step failed")

    async def maybe_review(self) -> None:
        """Once a minute: when jobs reached review since the last run, and the gap, the
        daily cap, a limit's reset and the admin's own planner session allow it, start
        a headless planner run in the planner container."""
        s = self.settings
        if not s.planner_auto_review or self.review_task is not None or self.docker is None:
            return
        if time.monotonic() - self._review_checked < REVIEW_CHECK_SECONDS:
            return
        self._review_checked = time.monotonic()
        if await self.records.city_paused():
            return
        now = datetime.now(UTC)
        # An audit day, once its audit has started: the audit-day worker finishes job after job, so the
        # gap and the daily cap do not hold. Its runs do not count the next day either.
        audit_day = (await self.records.state_get(audits.LAST_KEY) or {}).get("date")
        unlimited = audit_day == now.date().isoformat()
        last = await self.records.review_last()
        if last:
            if last["status"] == "limit" and last.get("sleep_until") and last["sleep_until"] > now:
                return
            if not unlimited and last["started_at"] > now - timedelta(minutes=s.planner_review_minutes):
                return
        since = now - timedelta(days=1)
        if audit_day:
            since = max(since, datetime.fromisoformat(audit_day).replace(tzinfo=UTC) + timedelta(days=1))
        if not unlimited and await self.records.reviews_since(since) >= s.planner_reviews_per_day:
            self.warn_once("review-cap", "automatic reviews: %s runs in 24 hours, none more until then",
                           s.planner_reviews_per_day)
            return
        self._warned.discard("review-cap")
        jobs = await self.records.jobs_awaiting_review()
        seen = await self.reviewed_until()
        new = [j["id"] for j in jobs if seen is None or ready_since(j) > seen]
        issues = [] if new else await self.issues_for_run()
        if not new and not issues:
            return
        if not await self.image_ready(s.planner_image):
            self.warn_once("review-image", "automatic reviews: image %s is not built", s.planner_image)
            return
        self._warned.discard("review-image")
        cid = await self.planner_container()
        if cid is not None:                 # the admin's own session must be quiet (no container: no session)
            code, out, _ = await self.docker.exec_run(cid, ["python", "-m", "city.planner", "idle",
                                                            str(s.planner_idle_minutes)], timeout=60)
            if code != 0:
                log.debug("automatic review waits: %s", out.strip()[-200:])
                return
        if issues:
            numbers = [i["number"] for i in issues]
            rid = await self.records.review_start([], "issues", numbers)
            log.info("automatic issue run %s: issues %s of %s", rid, numbers, s.issues_repo)
            self.review_task = asyncio.create_task(self.run_review(rid, [], [], issues))
            return
        ids = [j["id"] for j in jobs]
        rid = await self.records.review_start(ids)
        log.info("automatic review %s: jobs %s in review (new: %s)", rid, ids, new)
        self.review_task = asyncio.create_task(self.run_review(rid, ids, new))

    async def reviewed_until(self) -> datetime | None:
        """The start of the last run that looked at the jobs in review. A failed run saw nothing, but
        two failures in a row count as a look, or a broken planner would start again all day."""
        ended = await self.records.reviews_ended()
        if [r["status"] for r in ended[:2]] == ["failed", "failed"]:
            return ended[0]["started_at"]
        return next((r["started_at"] for r in ended if r["status"] == "done"), None)

    async def maybe_publish(self) -> None:
        """Self-publish: once a self-deployed commit has run city_publish_after_hours with
        no failed or rolled-back patch run since, push it to the city project's remote
        default branch (fast-forward only, through the project's credential)."""
        s = self.settings
        if not s.city_self_project or time.monotonic() - self._publish_checked < 600:
            return
        self._publish_checked = time.monotonic()
        published = await self.records.state_get("self_publish") or {}
        commit, at = publish_candidate(await self.records.state_get("live_commit"),
                                       await self.records.state_get("self_deploy"))
        if not commit or commit == published.get("commit"):
            return
        try:
            since = datetime.fromisoformat(str(at))
        except ValueError:
            return
        now = datetime.now(UTC)
        if now - since < timedelta(hours=s.city_publish_after_hours):
            return
        if await self.records.patch_failures_since(since):
            if published.get("blocked") != commit:     # a newer good rollout clears this
                await self.records.state_set("self_publish", {**{k: v for k, v in published.items() if k != "error"},
                                                              "blocked": commit,
                                                              "why": "a patch run failed or rolled back since the deploy"})
            return
        project = await self.records.project_by_name(s.city_self_project)
        if not project or not project.get("repo_url"):
            return
        ok, res, _ = await self.git("publish", {
            "url": project["repo_url"], "allowed_hosts": s.git_hosts, "commit": commit,
            "default_branch": project.get("default_branch") or "main", "hours": s.city_publish_after_hours},
            self.projects_root / project["name"], network=True, credential=project.get("credential"))
        if ok:
            link = res.get("pull_request") or res.get("create_link") or ""
            await self.records.state_set("self_publish", {"commit": commit, "at": now.isoformat(),
                                                          "branch": res.get("branch"), "link": link})
            log.info("self-publish: %s pushed to %s (%s)", commit[:10], res.get("branch"), link or "no link")
            try:
                from city import notify_push
                await notify_push.push_all(self.records, "City release ready to merge",
                                           f"{commit[:10]} ran {s.city_publish_after_hours} h without problems: "
                                           "merge its pull request to publish it.", link or f"{s.base_path}/security")
            except Exception:                   # noqa: BLE001 - a push never fails the publish
                log.exception("phone push failed")
        else:
            await self.records.state_set("self_publish", {**published, "error": str(res)[:500], "tried": commit,
                                                          "at_try": now.isoformat()})
            log.warning("self-publish of %s failed: %s", commit[:10], res)

    async def maybe_audit(self) -> None:
        """Audit days (city/audits.py): on a chosen weekday, once its UTC time has come,
        start one headless audit run of the planner, when no other planner run is going
        and the admin's own session is quiet."""
        if self.review_task is not None or self.docker is None:
            return
        if time.monotonic() - self._audit_checked < REVIEW_CHECK_SECONDS:
            return
        self._audit_checked = time.monotonic()
        settings = audits.normalize(await self.records.state_get(audits.STATE_KEY))
        now = datetime.now(UTC)
        state = await self.records.state_get(audits.LAST_KEY) or {}
        again = audits.try_again(settings, state, now)
        if not (again or audits.due(settings, now, state.get("date"))) or await self.records.city_paused():
            return
        if not await self.image_ready(self.settings.planner_image):
            return
        cid = await self.planner_container()
        if cid is not None:
            code, out, _ = await self.docker.exec_run(cid, ["python", "-m", "city.planner", "idle",
                                                            str(self.settings.planner_idle_minutes)], timeout=60)
            if code != 0:
                log.debug("audit waits: %s", out.strip()[-200:])
                return
        rid = await self.records.review_start([], "audit")      # first: a day only counts once its run exists
        await self.records.state_set(audits.LAST_KEY, {
            "date": now.date().isoformat(), "tries": (int(state.get("tries") or 0) if again else 0) + 1})
        log.info("audit run %s: %s", rid, ", ".join(settings["areas"]))
        self.review_task = asyncio.create_task(self.run_review(rid, [], [], audit=settings))

    # ----- git credentials: can each one still push? -----

    async def maybe_check_credentials(self) -> None:
        """Once a night, and as soon as a project's credential changes, run a dry-run push for each
        active project with pull requests on. A network error keeps the earlier verdict."""
        if self.docker is None or time.monotonic() - self._credcheck_checked < 60:
            return
        self._credcheck_checked = time.monotonic()
        now = datetime.now(UTC)
        saved = await self.records.state_get(CREDENTIAL_CHECKS_KEY) or {}
        checks = {k: v for k, v in saved.items() if k != "at"}
        changed = False
        for project in await self.records.project_list(include_archived=False):
            key = str(project["id"])
            if project.get("status") != "active" or not (
                    project.get("allow_pull_requests") and project.get("repo_url") and project.get("credential")):
                if checks.pop(key, None) is not None:
                    changed = True
                continue
            last = checks.get(key) or {}
            same = last.get("credential") == project["credential"] and last.get("url") == project["repo_url"]
            nightly = now.hour >= CREDENTIAL_CHECK_HOUR and last.get("date") != now.date().isoformat()
            if same and not nightly:
                continue
            entry = await self.check_credential(project, now, last if same else {})
            if entry is not None:
                checks[key] = entry
                changed = True
        if changed:
            await self.records.state_set(CREDENTIAL_CHECKS_KEY, checks)

    async def check_credential(self, project: dict, now: datetime, last: dict) -> dict | None:
        pdir = self.projects_root / project["name"]
        entry = {"credential": project["credential"], "url": project["repo_url"], "date": now.date().isoformat(),
                 "at": now.isoformat(timespec="seconds"), "verdict": last.get("verdict"),
                 "kind": last.get("kind"), "message": last.get("message", ""), "error": None}
        try:
            ok, res, _ = await self.git("pushcheck", {
                "url": project["repo_url"], "allowed_hosts": self.settings.git_hosts,
                "default_branch": project.get("default_branch") or "main"}, pdir, network=True,
                credential=project["credential"])
        except Exception as exc:  # noqa: BLE001
            ok, res = False, f"{type(exc).__name__}"
        if not ok:
            entry["error"] = redact(str(res))[:300]       # no verdict: the credential was not tested
            log.info("project %s: credential check gave no answer: %s", project["name"], entry["error"])
            return entry
        entry.update(verdict=res.get("verdict") if res.get("verdict") in ("ok", "refused") else last.get("verdict"),
                     kind=res.get("kind"), message=str(res.get("message") or "")[:500])
        if res.get("verdict") not in ("ok", "refused"):
            entry["error"] = entry["message"] or "unreachable"
            entry["message"] = last.get("message", "")
        log.info("project %s: credential check: %s", project["name"], res.get("verdict"))
        return entry

    # ----- automatic issue runs (the repo owner's GitHub issues) -----

    async def maybe_check_issues(self) -> None:
        """Every issues_check_minutes: ask GitHub for the repo owner's open issues, from a short-lived
        container on the egress network (the dispatcher has no internet), and save them."""
        s = self.settings
        if not s.issues_repo or self.docker is None:
            return
        now = time.monotonic()
        if self._issues_checked is not None and now - self._issues_checked < s.issues_check_minutes * 60:
            return
        self._issues_checked = now
        cid = None
        try:
            rs = RunSpec(image=s.git_image, cmd=["python", "-m", "city.issues", s.issues_repo],
                         env={"HOME": "/tmp",
                              "CITY_ISSUE_UPDATED_ATS":
                                  json.dumps(await self.records.issues_updated_at(s.issues_repo))},
                         network=self.net("egress"), memory_mb=128, pids=64, tmpfs_mb=16,
                         labels={"city.role": "issues"})
            cid = await self.docker.create(f"city-issues-{secrets.token_hex(4)}", rs.to_api())
            await self.docker.start(cid)
            await asyncio.wait_for(self.docker.wait(cid), timeout=120)
            out, _ = await self.docker.logs(cid, tail=5)
            ok, res, error = parse_task_output(out, "the issue check")
            if not ok or not isinstance((res or {}).get("issues"), list):
                self.warn_once("issues-fetch", "issue check of %s failed: %s", s.issues_repo, error or "no issues list")
                return
            self._warned.discard("issues-fetch")
            pending = await self.records.issues_sync(s.issues_repo, res["issues"])
            log.info("issue check of %s: %s issues of its owner, %s waiting for the planner",
                     s.issues_repo, len(res["issues"]), pending)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed check never stops the dispatcher
            self.warn_once("issues-fetch", "issue check of %s failed: %s: %s", s.issues_repo, type(exc).__name__, exc)
        finally:
            if cid is not None:
                await self.remove_quietly(cid)

    async def issues_for_run(self) -> list[dict]:
        """The issues the next run takes: pending ones, when the project they go to exists and is ready."""
        s = self.settings
        if not s.issues_repo:
            return []
        pending = await self.records.issues_pending(s.issues_repo, s.issues_per_run)
        if not pending:
            return []
        project = await self.records.project_by_name(s.issues_project) if s.issues_project else None
        if project is None or project.get("repo_state") != "ready":
            self.warn_once("issues-project", "issue runs wait: issues_project %r is not a ready city project",
                           s.issues_project)
            return []
        self._warned.discard("issues-project")
        return pending

    def review_spec(self, rid: int, ids: list[int], new: list[int], issues: list[dict] | None = None,
                    audit: dict | None = None) -> RunSpec:
        """The automatic review's container: the planner image with its home volume (the Claude
        login), the projects and the planner token. No Docker socket, no city code, no push key."""
        s = self.settings
        env = {"CITY_API": f"http://web:{s.port}{s.base_path}/api/planner"}
        if audit is not None:   # an audit run (audit days): the settings go in the environment
            cmd = ["audit", "--id", str(rid), "--minutes", str(audit["minutes"])]
            env["CITY_AUDIT_JSON"] = json.dumps(audit)
        elif issues:              # an issues run: the issues go in the environment, the jobs to issues_project
            cmd = ["issues", "--id", str(rid), "--repo", s.issues_repo, "--project", s.issues_project,
                   "--minutes", str(s.planner_review_timeout_minutes)]
            env["CITY_ISSUES_JSON"] = fit_issues(
                [{**{k: i[k] for k in ("number", "title", "body", "url")},
                  "state": i["state"], "owner_comments": i["owner_comments"],
                  "handled_updated_at": i["handled_updated_at"].isoformat() if i["handled_updated_at"] else None}
                 for i in issues])
        else:
            cmd = ["review", "--id", str(rid), "--jobs", ",".join(map(str, ids)), "--new", ",".join(map(str, new)),
                   "--minutes", str(s.planner_review_timeout_minutes)]
        return RunSpec(
            image=s.planner_image,
            cmd=cmd,
            env=env,
            mounts=[Mount(str(self.projects_root), str(self.projects_root)),
                    Mount(s.planner_token_file, "/run/secrets/planner_token", read_only=True)],
            volumes=[(f"{s.compose_project}_planner-home", "/home/planner")],
            network=self.net("egress"),
            memory_mb=1024,
            pids=512,
            tmpfs_mb=1024,
            tmpfs_exec=True,
            workdir=str(self.projects_root),
            labels={"city.role": "review", "city.review": str(rid)},
        )

    async def run_review(self, rid: int, ids: list[int], new: list[int], issues: list[dict] | None = None,
                         audit: dict | None = None) -> None:
        minutes = audit["minutes"] if audit else self.settings.planner_review_timeout_minutes
        cid = None
        try:
            cid = await self.docker.create(f"city-review-{rid}-{secrets.token_hex(3)}",
                                           self.review_spec(rid, ids, new, issues, audit).to_api())
            await self.docker.network_connect(self.net("planner"), cid)      # the city tools reach web here
            await self.docker.start(cid)
            try:
                code = await asyncio.wait_for(self.docker.wait(cid), timeout=(minutes + 5) * 60)
            except TimeoutError:
                await self.docker.kill(cid)
                await self.records.review_finish(rid, "failed", error=f"stopped after {minutes + 5} minutes")
                return
            out, err = await self.docker.logs(cid, tail=50)
            ok, res, error = parse_task_output(out, "the planner")
            if not ok or not isinstance(res, dict):
                await self.records.review_finish(rid, "failed", error=error or f"exit code {code}: {(err or out)[-1500:]}")
                log.info("automatic review %s failed: %s", rid, error)
                return
            status = res.get("status") if res.get("status") in ("done", "failed", "busy", "limit") else "failed"
            sleep_until = parse_utc(res.get("resets_at")) if res.get("resets_at") else None
            await self.records.review_finish(rid, status, summary=str(res.get("summary") or ""),
                                             error=res.get("error"), turns=res.get("turns"), sleep_until=sleep_until)
            if issues and status == "done":       # only a finished run took them; any other one leaves them pending
                await self.records.issues_handled(self.settings.issues_repo, issues, rid)
            log.info("automatic review %s: %s%s", rid, status,
                     f", sleeping until {sleep_until:%H:%M} UTC" if sleep_until else "")
            await self.records.reviews_prune()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("automatic review %s: dispatcher error", rid)
            if not self.stopping:
                await self.records.review_finish(rid, "failed", error=f"dispatcher error: {type(exc).__name__}: {exc}")
        finally:
            if cid is not None:
                await self.remove_quietly(cid)
            if audit and not self.stopping:      # a run that never got to work is tried again today
                await self.audit_ended(rid)
            self.review_task = None
            self.wake.set()

    async def audit_ended(self, rid: int) -> None:
        try:
            run = await self.records.review_get(rid) or {}
            state = await self.records.state_get(audits.LAST_KEY)
            await self.records.state_set(audits.LAST_KEY, audits.after_run(
                state, run.get("status") or "failed", run.get("sleep_until"), datetime.now(UTC)))
        except Exception:                        # noqa: BLE001
            log.exception("audit run %s: could not plan the next try", rid)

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

    async def wake_workers(self) -> None:
        """Sleeping workers whose time has come: a known reset time wakes them; after a
        back-off they first send one tiny test request (a wake-up check)."""
        for w in await self.records.workers_due():
            if not w["wake_check"]:
                if await self.records.worker_wake(w["id"], quota_ok=False):
                    await self.records.event(None, w["id"], "awake", {"reason": "quota reset time reached"})
                    log.info("worker %s: its quota reset time has come, it takes jobs again", w["slug"])
                continue
            latest = await self.records.wtask_latest(w["id"], ("test",))
            if latest and latest["status"] in ("pending", "running"):
                continue                                   # a test is on its way: its result decides
            if not self.memory_ok():
                continue
            await self.records.wtask_create(w["id"], "test", WAKE_CHECK)
            log.info("worker %s: back-off over, sending a test request before it takes jobs again", w["slug"])

    async def after_test(self, task: dict) -> None:
        """A test of a sleeping worker. Passed: awake. A quota error: sleep again, with the
        next back-off. Failed otherwise (a wake-up check only): awake, so the problem
        shows on its next job instead of hiding behind a sleep."""
        t = await self.records.wtask_get(task["id"])
        w = await self.records.worker_get(task["worker_id"])
        if not t or not w or w["status"] != "sleeping":
            return
        result = t.get("result") or {}
        wake_check = task.get("requested_by") == WAKE_CHECK
        if t["status"] == "done":
            await self.records.worker_wake(w["id"], quota_ok=True)
            await self.records.event(None, w["id"], "awake", {"reason": "a test request went through"})
            log.info("worker %s: test passed, it takes jobs again", w["slug"])
        elif result.get("quota") and t["status"] == "failed":
            now = datetime.now(UTC)
            until, source = wake_time(result, (w.get("config") or {}).get("limits") or {}, w["quota_hits"], now)
            note = f"quota still reached: sleeping until {until:%Y-%m-%d %H:%M} UTC ({SOURCES[source]})"
            await self.records.worker_sleep(w["id"], until, source in CHECK_FIRST, note)
            log.info("worker %s: %s", w["slug"], note)
        elif wake_check:
            await self.records.worker_wake(w["id"], quota_ok=False)
            await self.records.event(None, w["id"], "awake", {"reason": "the wake-up check failed: "
                                                                        + str(t.get("error") or "")[:300]})
            log.warning("worker %s: wake-up check failed (%s); awake anyway", w["slug"], t.get("error"))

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
        if task["kind"] == "test":
            try:
                await self.after_test(task)
            except Exception:  # noqa: BLE001 - the next wake-up check tries again
                log.exception("worker task %s: could not update the sleeping worker", tid)
            self.wake.set()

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
        cancelled = timed_out = code_sent = False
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
                if kind == "login" and not code_sent:
                    code_sent = await self.deliver_signin_code(tid, cid)
                if status == "cancelled" and not cancelled:
                    cancelled = True
                    await self.docker.kill(cid)
                elif time.monotonic() > deadline and not timed_out:
                    timed_out = True
                    await self.docker.kill(cid)
            stdout, stderr = await self.docker.logs(cid)
        finally:
            await self.remove_quietly(cid)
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

    # ----- restart a service (the City page) -----

    async def start_restarts(self) -> None:
        if self.restarts:
            return
        task = await self.records.stask_claim(("restart",), exclude_requested_by=("watchdog",))
        if task:
            t = asyncio.create_task(self.run_restart(task))
            self.restarts.add(t)
            t.add_done_callback(self.restarts.discard)

    async def run_restart(self, task: dict) -> None:
        service = str((task.get("options") or {}).get("service") or "")
        project = self.settings.compose_project
        try:
            found = [c for c in await self.docker.list(f"com.docker.compose.project={project}")
                     if service_of(c) == service]          # never a job container from a compose-built image
            if not found:
                await self.records.stask_finish(task["id"], False, f"no container for the service {service!r}")
                return
            await self.records.event(None, None, "service restarted", {"service": service, "by": task["requested_by"]})
            if service == "dispatcher":
                # Restarting itself: the task is done before the restart stops this process.
                await self.records.stask_finish(task["id"], True)
                log.info("restarting the dispatcher, as %s asked", task["requested_by"])
            for c in found:
                await self.docker.restart(c["Id"])
            await self.records.stask_finish(task["id"], True)
            log.info("service %s restarted, as %s asked", service, task["requested_by"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("restart of %s failed: %s", service, exc)
            await self.records.stask_finish(task["id"], False, f"{type(exc).__name__}: {exc}"[:500])

    # ----- previews -----

    async def start_previews(self) -> None:
        if await self.records.city_paused() or await self.records.claims_paused():
            return
        while self.busy() < self.settings.max_running:
            avail = mem_available_mb()
            if avail is not None and avail < self.settings.preview_memory_mb + self.settings.memory_reserve_mb:
                self.warn_once("preview-memory", "a preview waits for memory: %s MB available", avail)
                return
            self._warned.discard("preview-memory")
            p = await self.records.preview_claim()
            if not p:
                return
            log.info("job %s: building its preview", p["job_id"])
            self.previews[p["job_id"]] = asyncio.create_task(self.run_preview(p))

    async def prune_previews(self) -> None:
        """Remove previews of old terminal jobs and jobs that no longer exist."""
        root = Path(self.settings.previews_dir)
        if not root.is_dir():
            return
        keep = await self.records.preview_job_ids()
        jobs = await self.records.job_list(limit=1_000_000)
        expired = job_cleanup.old_preview_ids(jobs, self.settings.previews_keep_days)
        for entry in root.iterdir():
            base = entry.name.split(".")[0]
            if base.isdigit() and (int(base) not in keep or int(base) in expired) and int(base) not in self.previews:
                await asyncio.to_thread(remove_preview, root, int(base))
                log.info("preview of job %s removed: %s", base,
                         "the job is finished" if int(base) in expired else "the job is gone")

    async def run_preview(self, p: dict) -> None:
        job_id = p["job_id"]
        try:
            await run_preview(self, p)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("job %s: preview build failed", job_id)
            if not self.stopping:
                await self.records.preview_finish(job_id, False, "", f"dispatcher error: {type(exc).__name__}: {exc}")
        finally:
            self.previews.pop(job_id, None)
            self.wake.set()

    # ----- git tasks -----

    async def git(self, op: str, spec: dict, pdir: Path | None, *, network: bool,
                  on_progress=None, credential: str | None = None) -> tuple[bool, dict | str, str]:
        """One git operation; those that write in a project's repository go one after the other
        (two fetches at once fail on "cannot lock ref")."""
        if op not in REPO_WRITERS:
            return await self._git(op, spec, pdir, network=network, on_progress=on_progress, credential=credential)
        async with self.repo_locks.setdefault(str(pdir), asyncio.Lock()):
            return await self._git(op, spec, pdir, network=network, on_progress=on_progress, credential=credential)

    async def _git(self, op: str, spec: dict, pdir: Path | None, *, network: bool,
                   on_progress=None, credential: str | None = None) -> tuple[bool, dict | str, str]:
        """Run one git operation in a short-lived container. Returns (ok, result or error, progress).
        A credential (a saved one's name) is mounted read-only, alone, for a private repository."""
        task = {"op": op, **spec}
        mounts = []
        env = {"CITY_TASK": json.dumps(task), "HOME": "/tmp", "CITY_PROJECTS_DIR": str(self.projects_root)}
        if credential and network:
            try:
                cred_path = credentials.path_of(self.settings.git_credentials_dir, credential)
            except credentials.CredentialError:
                return False, (f"the git credential {credential!r} is gone: pick another one on the project's page"
                               " (Settings, Git credentials)"), ""
            mounts.append(Mount(str(cred_path), CREDENTIAL_TARGET, read_only=True))
            env["CITY_GIT_CREDENTIAL"] = CREDENTIAL_TARGET
        if pdir is not None:
            pdir.mkdir(mode=0o770, exist_ok=True)
            task["project_dir"] = str(pdir)
            env["CITY_TASK"] = json.dumps(task)
            mounts.append(Mount(str(pdir), str(pdir)))
        rs = RunSpec(
            image=self.settings.git_image,
            cmd=["python", "-m", "city.projects.gittask"],
            env=env,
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
            await self.remove_quietly(cid)
        ok, result, error = parse_task_output(stdout)
        return ok, (result if ok else error), tail_lines(stderr, 30)

    async def run_push(self, tid: int, project: dict, args: dict, pdir: Path) -> None:
        """Build the branch (when the project has a build command), then push it to a branch
        of the remote and open a pull request, with the project's saved credential."""
        lines: list[str] = []

        async def say(text: str) -> None:
            lines.append(text)
            await self.records.task_output(tid, "\n".join(lines)[-20_000:])

        async def show(text: str) -> None:
            await self.records.task_output(tid, "\n".join(lines + [text])[-20_000:])

        async def fail(message: str) -> None:
            await self.records.task_finish(tid, False, "\n".join(lines)[-20_000:], None, message[:1000])
            log.info("project %s: push %s refused: %s", project["name"], tid, message.splitlines()[0])

        if not project.get("allow_pull_requests"):
            return await fail("pull requests are off for this project: an admin turns them on on its page")
        if not project.get("repo_url"):
            return await fail("the project has no remote repository")
        if not project.get("credential"):
            return await fail("the project has no saved git credential: an admin picks one that can write")
        source = str(args.get("source") or project.get("default_branch") or "main")
        expect = None
        if project.get("output_dir") is not None and (project.get("build_cmd") or "").strip():
            await say(f"building {source} first: a branch that does not build is never pushed")
            ok, res, _ = await self.git("export", {"folder": f"push-{tid}", "branch": source}, pdir, network=False)
            if not ok:
                return await fail(str(res))
            src, expect = Path(res["dir"]), res["head"]
            await say(f"commit {expect[:12]}")
            try:
                await build_tree(self, project, src, say, lines, show, f"city-pushbuild-{tid}",
                                 {"city.role": "build", "city.project": project["name"]})
            except PreviewError as exc:
                return await fail(f"{exc}: nothing was pushed")
            finally:
                await asyncio.to_thread(shutil.rmtree, src.parent, True)
            await say("build passed")
        await say(f"pushing {source}")
        ok, res, out = await self.git("push", {
            "url": project["repo_url"], "allowed_hosts": self.settings.git_hosts, "source": source,
            "branch": args.get("branch") or "", "default_branch": project.get("default_branch") or "main",
            "title": args.get("title") or "", "description": args.get("description") or "", "expect_head": expect,
        }, pdir, network=True, credential=project.get("credential"))
        if not ok:
            return await fail(str(res))
        await say(res.get("pull_request") or res.get("create_link") or "pushed")
        await self.records.task_finish(tid, True, "\n".join(lines)[-20_000:], res, None)
        await self.records.event(None, None, "pull_request", {"project": project["name"], "task": tid,
                                                              "branch": res.get("branch"),
                                                              "url": res.get("pull_request") or res.get("create_link")})
        log.info("project %s: %s pushed (%s)", project["name"], res.get("branch"),
                 res.get("pull_request") or res.get("create_link") or "no link")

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
                                          network=True, credential=args.get("credential"))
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
        if kind == "push":
            await self.run_push(tid, project, args, pdir)
            return
        if kind == "clone":
            ok, res, out = await self.git("clone", {"url": project["repo_url"], "allowed_hosts": hosts,
                                                    "branch": args.get("branch")},
                                          pdir, network=True, on_progress=progress, credential=project.get("credential"))
        else:
            ok, res, out = await self.git("init", {"branch": args.get("branch") or "main"}, pdir, network=False)
        await self.records.task_finish(tid, ok, out, res if ok else None, None if ok else str(res))
        await self.records.project_set_repo(project["id"], "ready" if ok else "failed",
                                            res.get("default_branch") if ok else None)
        log.info("project %s: %s %s", project["name"], kind, "done" if ok else f"failed: {res}")
        self.wake.set()
