"""A worker outside its jobs: test, login and logout tasks, and waking up after a quota."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import UTC, datetime

from city.adapters.common import strip_ansi
from city.dispatcher.docker import DockerError, RunSpec
from city.dispatcher.quota import CHECK_FIRST, SOURCES, wake_time
from city.dispatcher.helpers import parse_task_output, redact, tail_lines

log = logging.getLogger("city.dispatcher")
MAX_WORKER_TASKS = 2
WORKER_TASK_TIMEOUTS = {"test": 600, "login": 900}
WAKE_CHECK = "dispatcher: wake-up check"      # requested_by of the test sent after a quota back-off


class WorkerCare:
    """Part of the Dispatcher (service.py), which holds the state these methods read."""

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

    def clean_log(self, text: str, n: int = 80) -> str:
        return redact(tail_lines(strip_ansi(text), n))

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
