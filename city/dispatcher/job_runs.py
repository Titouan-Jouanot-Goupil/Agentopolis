"""One job's run, from its claim to its next status: the workspace, the container, the watch,
and where the job goes once it ends (review, back to ready, failed)."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import httpx
import psycopg
from psycopg_pool import PoolTimeout

from city import chat, chatfiles
from city.chatguard import CANARY_ENV
from city.dispatcher import deps
from city.dispatcher.docker import DockerError, Mount, RunSpec
from city.dispatcher.helpers import (LOG_TAIL_LINES, clean_report, job_branch, read_file_safely, remove_file_safely,
                                     tail_lines, write_file_safely)
from city.dispatcher.quota import CHECK_FIRST, SOURCES, wake_time

log = logging.getLogger("city.dispatcher")

REPORT_MAX_BYTES = 256 * 1024
LEASE_BEAT_SECONDS = 60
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


@dataclass(frozen=True)
class Run:
    """A prepared job: what its container needs, and where its work is."""
    job: dict
    worker: dict
    project: dict
    pdir: Path
    branch: str
    base: str | None
    logs_dir: Path
    work_dir: Path
    node_modules: Path | None
    minutes: int
    files: tuple[Path, Path] | None = None       # a question's: (what the worker gets, what it sends back)

    @property
    def id(self) -> int:
        return self.job["id"]


class End(NamedTuple):
    """How a job's container ended."""
    code: int
    timed_out: bool
    cancelled: bool
    oom: bool
    log_tail: str


def task_file(run: Run, answers: list | dict) -> dict:
    """job.json: all the worker's adapter knows about its job."""
    job, project = run.job, run.project
    return {
        "id": run.id, "kind": job.get("kind") or "work", "project": project["name"], "title": job["title"], "goal": job["goal"],
        "context": job["context"], "done_criteria": job["done_criteria"], "capability": job["capability"],
        "branch": run.branch, "base_commit": run.base, "attempt": job["attempts"],
        "handoff_count": job["handoff_count"], "planner_feedback": job.get("planner_feedback"),
        "resumed_from": job.get("resumed_from"), "token_budget": job.get("token_budget"),
        "previous_outcome": (job.get("report") or {}).get("outcome"),
        "answers": answers,
        "build": {"node_modules": run.node_modules is not None,
                  "build_cmd": (project.get("build_cmd") or "").strip() if run.node_modules is not None else ""},
    }


class JobRuns:
    """Part of the Dispatcher (service.py), which holds the state these methods read."""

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
        run = await self.prepare_run(job, worker)
        if run is None:
            return
        end = await self.run_container(run)
        await self.file_result(run, end)
        if job.get("kind") == "chat":
            await self.deliver_answers()              # someone is waiting in front of the page

    async def prepare_run(self, job: dict, worker: dict) -> Run | None:
        """The workspace: fetch the remote, then a full clone on the job's own branch, from repo's
        default branch, with the jobs it depends on merged in. None: it failed, and the job says why."""
        job_id = job["id"]
        project = await self.records.project_get(job["project_id"])
        pdir = self.projects_root / project["name"]
        branch = job_branch(job)
        ok, res, _ = await self.git("prepare", {
            "job_id": job_id, "branch": branch, "default_branch": project["default_branch"] or "main",
            "dependencies": await self.records.job_branches(job.get("depends_on") or []),
            "base_commit": job.get("base_commit"),
        }, pdir, network=bool(project["repo_url"]), credential=project.get("credential"))
        if not ok:
            await self.records.job_finish(job_id, "failed", error=f"could not prepare the workspace: {res}")
            return None
        base = res.get("base_commit") or job.get("base_commit")
        if res.get("fetch_error"):
            log.warning("job %s: the remote gave no answer, it starts from the city's copy: %s", job_id, res["fetch_error"])
            await self.records.event(job_id, worker["id"], "fetch failed", {"error": res["fetch_error"]})
        if res.get("created"):
            await self.records.job_prepared(job_id, branch, base, res["workdir"])
            if res.get("dependencies_merged"):
                await self.records.event(job_id, worker["id"], "dependencies merged",
                                         {"branches": res["dependencies_merged"]})
        work_dir, logs_dir = pdir / "work" / str(job_id), pdir / "logs" / str(job_id)
        run = Run(job=job, worker=worker, project=project, pdir=pdir, branch=branch, base=base,
                  logs_dir=logs_dir, work_dir=work_dir,
                  files=await self.question_files(job, logs_dir) if job.get("kind") == "chat" else None,
                  node_modules=await self.job_deps(job_id, project, work_dir, worker),
                  minutes=int(worker["config"].get("limits", {}).get("job_minutes", 60)))
        answers = await self.records.job_answers_for(job.get("depends_on") or [])
        write_file_safely(run.logs_dir, "job.json", json.dumps(task_file(run, answers), indent=2).encode())
        # The last run's report (kept in the database) must not pass for this run's
        # if this container dies before it writes one; an old stop request must not
        # stop this run.
        remove_file_safely(run.logs_dir, "report.json")
        remove_file_safely(run.logs_dir, "STOP")
        return run

    async def question_files(self, job: dict, logs_dir: Path) -> tuple[Path, Path]:
        """The conversation's files, laid out for the worker, and the folder for the ones it sends."""
        about = job.get("pre_review") or {}
        rows = await self.records.chat_files_until(about["asker"], about["message"], chat.HISTORY + 1) \
            if about.get("message") else []
        files = []
        for row in chatfiles.given(rows):
            found = await self.records.chat_file(about["asker"], row["id"])
            if found:
                files.append((row["as"], bytes(found["data"])))
        return chatfiles.lay_out(logs_dir, files)

    def job_spec(self, run: Run) -> RunSpec:
        """The job container: the workspace, the logs, and the shared install when there is one."""
        job, worker = run.job, run.worker
        env, volumes = self.worker_env(worker)
        env.update({"CITY_JOB_ID": str(run.id), "CITY_JOB_MINUTES": str(run.minutes)})
        if job.get("kind") == "chat" and (job.get("pre_review") or {}).get("canary"):
            env[CANARY_ENV] = job["pre_review"]["canary"]     # a leak of it in the answer = a prompt injection worked
        mounts, extra = [Mount(str(run.work_dir), "/work"), Mount(str(run.logs_dir), "/logs")], {}
        if run.files is not None:
            mounts += [Mount(str(run.files[0]), f"{chatfiles.MOUNT}/in", read_only=True),
                       Mount(str(run.files[1]), f"{chatfiles.MOUNT}/out")]
            env["CITY_FILES_DIR"] = chatfiles.MOUNT
        if run.node_modules is not None:
            # The shared install, read-only: the worker can build without downloading anything.
            more, extra = deps.mounts_for(run.node_modules, "/work")
            mounts += more
            env.update({k: v for k, v in deps.node_env(self.settings).items() if k != "HOME"})
            env["NODE_OPTIONS"] = f"--max-old-space-size={max(256, self.settings.job_memory_mb - 512)}"
        return RunSpec(
            image=worker["image"],
            env=env,
            mounts=mounts,
            volumes=volumes,
            network=self.net(worker["config"].get("network", "none")),
            memory_mb=self.settings.job_memory_mb,
            tmpfs_mb=512,
            tmpfs_extra=extra,
            workdir="/work",
            labels={"city.role": "job", "city.job": str(run.id), "city.worker": worker["slug"],
                    "city.project": run.project["name"]},
        )

    async def run_container(self, run: Run) -> End:
        """Start the job's container, follow it to its end and remove it."""
        spec = self.job_spec(run)
        await self.ensure_volumes(run.worker, spec.volumes)
        name = f"city-job-{run.id}-{run.job['attempts']}-{secrets.token_hex(3)}"
        held = deps.hold(self, run.node_modules) if run.node_modules is not None else None
        try:
            cid = await self.docker.create(name, spec.to_api())
        except BaseException:
            deps.release(self, held)
            raise
        try:
            await self.docker.start(cid)
            await self.records.job_started(run.id, cid)
            self.output_at[run.id] = time.time()
            await self.records.event(run.id, run.worker["id"], "started",
                                     {"container": name, "image": run.worker["image"]})
            log.info("job %s: container %s started", run.id, name)
            code, timed_out, cancelled = await self.watch(run.id, cid, run.minutes, run.worker["id"], run.logs_dir)
            info = await self.docker.inspect(cid) or {}
            oom = bool(info.get("State", {}).get("OOMKilled"))
            try:
                stdout, stderr = await self.docker.logs(cid, tail=LOG_TAIL_LINES * 2)
            except DockerError:                  # removed from outside (docker rm -f): its log is gone
                stdout, stderr = "", "(the container was removed before its log could be read)"
        finally:
            await self.remove_quietly(cid)
            deps.release(self, held)
        return End(code, timed_out, cancelled, oom,
                   tail_lines(stdout + ("\n" + stderr if stderr.strip() else "")))

    async def collect(self, run: Run) -> dict | None:
        """The branch brought back into the main repository, and its diff kept for the website."""
        if not run.base or run.job.get("kind") == "chat":      # a question has no work to bring back
            return None
        ok, res, _ = await self.git("collect", {"job_id": run.id, "branch": run.branch, "base_commit": run.base},
                                    run.pdir, network=False)
        if not ok:
            return {"error": res}
        if "diff" in res:
            diff, truncated = res.pop("diff"), bool(res.pop("diff_truncated", False))
            await self.records.job_diff_save(run.id, diff, truncated, res.get("head"))
        return res

    async def file_result(self, run: Run, end: End) -> None:
        """The report and the commits decide where the job goes next."""
        job_id, worker = run.id, run.worker
        report = clean_report(read_file_safely(run.logs_dir, "report.json", REPORT_MAX_BYTES))
        if worker["cost_class"] == "paid":
            await self.record_spend(worker, report, job_id=job_id)
        verified = await self.collect(run)
        if end.cancelled:
            await self.records.job_renew_lease(job_id, end.log_tail)
            await self.records.event(job_id, worker["id"], "stopped", {"reason": "cancelled"})
        elif end.timed_out:
            await self.run_failed(run, end, verified, f"stopped after its {run.minutes}-minute time limit")
        elif report is None and (end.oom or end.code in KILLED_CODES):
            await self.job_killed(job_id, worker, end.code, end.log_tail, oom=end.oom)
        elif report is None:
            await self.run_failed(run, end, verified,
                                  f"the container exited with code {end.code} without writing a report")
        elif report.get("quota"):
            await self.quota_hit(job_id, worker, report, end.log_tail, verified)
        elif report.get("outcome") == "handoff":
            await self.handed_off(job_id, worker, report, end.log_tail, verified, end.code)
        elif report.get("outcome") == "unreachable":
            await self.unreachable(job_id, worker, report, end.log_tail, verified)
        else:
            await self.reported(run, end, report, verified)

    async def reported(self, run: Run, end: End, report: dict, verified: dict | None) -> None:
        """A finished run: its job waits in review, and its commits are built."""
        await self.records.worker_quota_ok(run.worker["id"])
        report.update({"exit_code": end.code, "oom_killed": end.oom, "verified": verified})
        await self.records.job_finish(run.id, "in_review", report=report, log_tail=end.log_tail)
        await self.records.event(run.id, run.worker["id"], "report", {
            "outcome": report.get("outcome"), "exit_code": end.code,
            "commits": (verified or {}).get("commits"), "files": len((verified or {}).get("files") or []),
        })
        log.info("job %s: report written (%s), in review", run.id, report.get("outcome"))
        await self.build_check(run.id, run.project, verified, run.worker["id"])

    async def run_failed(self, run: Run, end: End, verified: dict | None, error: str) -> None:
        await self.records.job_finish(run.id, "failed", report={"verified": verified} if verified else None,
                                      log_tail=end.log_tail, error=error)
        await self.records.event(run.id, run.worker["id"], "failed", {"error": error, "exit_code": end.code})
        log.info("job %s failed: %s", run.id, error)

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
        await self.observe_limit(job_id, worker, report, window_start, now)

    async def observe_limit(self, job_id: int, worker: dict, report: dict, window_start: datetime,
                            now: datetime) -> None:
        """What the worker used before its quota ran out: the most seen so far is its observed limit."""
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
                    stop_sent = await self.ask_to_stop(job_id, worker_id, logs_dir)
        finally:
            if not waiter.done():
                waiter.cancel()

    async def ask_to_stop(self, job_id: int, worker_id: int, logs_dir: Path) -> bool:
        """Write the STOP file when the run should hand off now: its worker was disabled, removed
        or locked, or the city is patching its images. True once it is written."""
        w = await self.records.worker_get(worker_id)
        if w and w["status"] in STOP_WHEN:
            # A locked worker (the paid lock closed, the monthly cap reached) makes no
            # more model calls: it stops at once, and the city writes the handoff.
            no_model = "\nno-model" if w["status"] == "locked" else ""
            write_file_safely(logs_dir, "STOP", f"the worker was {w['status']}{no_model}\n".encode())
            await self.records.event(job_id, worker_id, "stop_requested", {"worker": w["status"]})
            log.info("job %s: its worker is %s: asking it to finish its step and hand off", job_id, w["status"])
            return True
        if (await self.records.claims_paused() or {}).get("reason") != "patching":
            return False
        self.stopped_for[job_id] = "patching"
        write_file_safely(logs_dir, "STOP", b"the city is patching its images\n")
        await self.records.event(job_id, worker_id, "stop_requested", {"city": "patching"})
        log.info("job %s: the city is patching: asking it to finish its step and hand off", job_id)
        return True
