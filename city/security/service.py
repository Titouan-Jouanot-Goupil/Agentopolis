"""The security service's loop (`city-security run`).

Every night, at security_nightly_utc: scan, back up the database, check the
pinned tools for new releases, then a patch run (unless security_auto_patch is
off). In between, it runs what the website or the CLI asks for: a scan, a
patch run, a rollback of the last patch run, a backup.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from city import fullstop
from city.security import selfdeploy, backup as backups
from city.security import images as cat
from city.security import patch, releases, scan, selfupdate
from city.security import summary as nightly_summary
from city.security.compose import Compose, clean_clone
from city.workers.files import WORKER_REBUILD_KEY
from city.dispatcher.docker import service_of

log = logging.getLogger("city.security")
HEARTBEAT = Path("/tmp/security-heartbeat")
NIGHTLY_KEY = "security_nightly"
NIGHT_TRIES = 2                           # a night cut by a reboot or a crash starts again once
NIGHTLY_WINDOW = timedelta(hours=3)       # a night missed (VM off) waits for the next one
KINDS = ("scan", "patch", "rollback", "backup", "full_stop")   # its share of security_tasks; the tester takes the rest
WATCHDOG_RESTARTS = ("restart",)


def nightly_due(now: datetime, at: str, last_date: str | None) -> bool:
    hh, mm = (int(x) for x in at.split(":"))
    start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return start <= now < start + NIGHTLY_WINDOW and last_date != start.date().isoformat()



class _SkipSelfUpdate(Exception):
    """Self-deploy is on and found nothing to deploy: skip the tag-based self-update."""

class SecurityService:
    def __init__(self, settings, records, docker):
        self.settings, self.records, self.docker = settings, records, docker
        self.last_run: int | None = None         # the last patch run this service made

    async def run_forever(self) -> None:
        await self.recover()
        beat = asyncio.create_task(self.heartbeat())
        try:
            while True:
                if not await self.step():
                    await asyncio.sleep(10)
        finally:
            beat.cancel()

    async def step(self) -> bool:
        """One pass of the loop: True if it ran something (look again at once)."""
        # A self-update's helper writes its result once this container is healthy,
        # so after it started: look for it on every pass, not only at start.
        await patch.finish_self_update(self.records, log=log.info)
        task = await self.records.stask_claim(KINDS)
        if not task:
            task = await self.records.stask_claim(WATCHDOG_RESTARTS, only_requested_by=("watchdog",))
        if task:
            await self.do(task)
            return True
        last = await self.records.state_get(NIGHTLY_KEY)
        if nightly_due(datetime.now(UTC), self.settings.security_nightly_utc, (last or {}).get("date")):
            await self.nightly()
            return True
        today = datetime.now(UTC).date().isoformat()
        if getattr(self, "_summary_failed", None) != today and \
                nightly_summary.due(datetime.now(UTC), await self.records.state_get(nightly_summary.STATE_KEY)):
            try:
                await self.morning_summary()
                return True
            except Exception:                   # noqa: BLE001 - never stops the loop; tried again tomorrow
                self._summary_failed = today
                log.exception("morning summary failed")
        return False

    async def morning_summary(self) -> dict:
        """The last 24 hours in a few lines: the Security page's "Last night" box and a phone push."""
        import shutil
        now = datetime.now(UTC)
        try:
            usage = shutil.disk_usage("/")
            disk = 100.0 * usage.used / usage.total
        except OSError:
            disk = None
        result = nightly_summary.build(
            now, nightly=await self.records.state_get(NIGHTLY_KEY),
            self_deploy=await self.records.state_get(selfdeploy.STATE_KEY),
            self_publish=await self.records.state_get("self_publish"),
            self_project=getattr(self.settings, "city_self_project", "") or "",
            patch_runs=await self.records.patch_runs(10), backups=await self.records.backups_recent(5),
            tests=await self.records.test_runs(100), scans=await self.records.scans_recent(5), findings=await self.records.findings_counts(), disk_pct=disk)
        await self.records.state_set(nightly_summary.STATE_KEY, result)
        title, body = nightly_summary.push_text(result)
        await self._push(title, body)
        log.info("%s: %s", title, body)
        return result

    async def heartbeat(self) -> None:
        while True:
            HEARTBEAT.touch()
            await asyncio.sleep(15)

    async def recover(self) -> None:
        """After a restart: close what was left running, resume claims a run paused."""
        n = await self.records.stasks_interrupted(KINDS) + await self.records.patch_interrupted()
        paused = await self.records.claims_paused()
        if paused and paused.get("reason") == "patching":
            await self.records.claims_resume()
            log.warning("job claims were paused by an interrupted patch run: resumed")
        if n:
            log.warning("closed %d task(s) or run(s) interrupted by a restart", n)
            await self._fail_interrupted_worker_rebuilds()
            await self._night_again()
        await patch.finish_self_update(self.records, log=log.info)
        await self._undo_interrupted_deploy()
        await self.back_from_full_stop()

    async def _night_again(self) -> None:
        """This restart cut a nightly run: let it start again tonight (its steps can be repeated),
        once, so a run that crashes the service cannot loop."""
        night = await self.records.state_get(NIGHTLY_KEY) or {}
        if night.get("started") and not night.get("finished") and int(night.get("tries") or 1) < NIGHT_TRIES:
            await self.records.state_set(NIGHTLY_KEY, {"date": None, "tries": int(night.get("tries") or 1)})
            log.warning("the nightly run was cut by a restart: it starts again if its window is still open")

    async def _undo_interrupted_deploy(self) -> None:
        """A restart in the middle of a self-deploy: the checkout goes back, so the next night sees
        a commit to deploy instead of believing it already runs."""
        state = await self.records.state_get(selfdeploy.STATE_KEY) or {}
        pending = state.pop("deploying", None)
        if not pending:
            return
        reverted, out = await selfdeploy.revert(pending["previous"])
        state.pop("at", None)
        await self.records.state_set(selfdeploy.STATE_KEY, {**state, "result": "interrupted",
                                                            "at": datetime.now(UTC).isoformat()})
        message = f"Self-deploy of {pending['target'][:10]} was cut by a restart; it is tried again tonight."
        if not reverted:
            message = (f"Self-deploy was cut by a restart and /srv/city/app could not go back to"
                       f" {pending['previous'][:10]}: {out[-200:]}")
        log.warning("%s", message)
        await self.records.state_set("city_update_notice", {"message": message})

    async def back_from_full_stop(self) -> None:
        """The city is up again after a full stop: drop the wake file, note when, tell the phones."""
        try:
            state = await self.records.state_get(fullstop.STATE_KEY) or {}
            fullstop.WAKE_DIR.joinpath(fullstop.WAKE_FILE).unlink(missing_ok=True)
            if not state.get("wake_at") or state.get("back_at"):
                return
            back = datetime.now(UTC).isoformat()
            await self.records.state_set(fullstop.STATE_KEY, {**{k: v for k, v in state.items() if k != "at"},
                                                              "stopped_at": state.get("stopped_at"), "back_at": back})
            log.info("back from a full stop (asked for %s)", state.get("wake_at"))
            await self._push("City is back", f"The city started again after its full stop ({back[:16]} UTC).")
        except Exception:                       # noqa: BLE001 - never blocks the service's start
            log.exception("could not record the end of a full stop")

    async def _push(self, title: str, body: str) -> None:
        try:
            from city import notify_push
            await notify_push.push_all(self.records, title, body, f"{self.settings.base_path}/")
        except Exception:                       # noqa: BLE001 - a push never fails an operation
            log.exception("phone push failed")

    async def _pushes_sent(self) -> None:
        """The website sends the notifications: up to 16 s for it to do so before it stops too."""
        try:
            for _ in range(8):
                if not await self.records.push_queue_waiting():
                    return
                await asyncio.sleep(2)
        except Exception:                       # noqa: BLE001 - never in the way of a stop
            log.exception("could not wait for the notifications")

    async def full_stop(self, task: dict) -> None:
        """Stop every city container until the wake time; this service stops itself last.
        The host timer (ops/wake.py) starts the city again from the wake file."""
        options = task.get("options") or {}
        try:
            when = fullstop.parse_wake(options.get("wake_at", ""))
        except ValueError:
            await self.records.stask_finish(task["id"], False, "no valid wake time")
            return
        if await self.records.patch_running():
            await self.records.stask_finish(task["id"], False, "a patch run is running: try again after it")
            return
        try:
            fullstop.WAKE_DIR.mkdir(parents=True, exist_ok=True)
            fullstop.WAKE_DIR.joinpath(fullstop.WAKE_FILE).write_text(when.astimezone(UTC).isoformat() + "\n")
        except OSError as exc:
            await self.records.stask_finish(task["id"], False, f"cannot write the wake file: {exc}")
            return
        stopped_at = datetime.now(UTC).isoformat()
        await self.records.state_set(fullstop.STATE_KEY, {"wake_at": when.astimezone(UTC).isoformat(),
                                                          "stopped_at": stopped_at, "by": task.get("requested_by")})
        await self._push("City stopping", f"Full stop until {when.astimezone(UTC):%Y-%m-%d %H:%M} UTC.")
        await self._pushes_sent()
        await self.records.stask_finish(task["id"], True, None)
        log.warning("full stop until %s: stopping every container", when.isoformat())
        running = await self.docker.running()
        for c in fullstop.stop_order(running, service_of):
            try:
                await self.docker.stop(c["Id"])
            except Exception:                   # noqa: BLE001 - stop the rest anyway
                log.exception("could not stop container %s", c.get("Names"))
        own = [c for c in running if service_of(c) == "security"]
        for c in own:                           # last: the daemon carries the stop out on its side
            await self.docker.stop(c["Id"])

    async def self_deploy(self) -> bool:
        """Nightly self-deploy (city/security/selfdeploy.py). True when it ran a patch run."""
        name = self.settings.city_self_project
        project = await self.records.project_by_name(name)
        if project is None:
            await self.records.state_set("city_update_notice", {"message": f"Self-deploy: no project named {name}"})
            return False
        state = await self.records.state_get(selfdeploy.STATE_KEY) or {}
        repo = Path(project["path"]) / "repo"
        result = await selfdeploy.fast_forward(
            repo, project.get("default_branch") or "main", state,
            paused=bool(await self.records.city_paused()), patch_running=bool(await self.records.patch_running()))
        for line in result.lines:
            log.info("%s", line)
        await self.records.state_set("city_update_notice", {"message": result.notice} if result.notice else {})
        if not result.applied:
            return False
        kept = {k: v for k, v in state.items() if k not in ("at", "deploying")}
        # Written first: recover() reads it when a reboot cuts the run below.
        await self.records.state_set(selfdeploy.STATE_KEY, {
            **kept, "deploying": {"target": result.target, "previous": result.previous}})
        outcome = await self.patch({"force": True, "all_or_nothing": True}, f"self-deploy {result.target[:10]}",
                                   initial_log=result.lines)
        now = datetime.now(UTC).isoformat()
        if outcome in ("ok", "nothing"):
            await self.records.state_set(selfdeploy.STATE_KEY, {
                **{k: v for k, v in kept.items() if k not in ("failed", "fix_job", "reverted")},
                "deployed": result.target, "at": now, "result": outcome, "run": self.last_run})
            return True
        reverted, out = await selfdeploy.revert(result.previous)
        tail = await self.records.patch_log_last() or ""
        job = selfdeploy.fix_job(result.target, tail)
        job_id = await self.records.job_create(project["id"], job["title"], job["goal"], job["context"],
                                               job["done_criteria"], capability="research", priority=50)
        log.warning("self-deploy of %s ended %s; reverted=%s; fix job %s", result.target[:10], outcome, reverted, job_id)
        await self.records.state_set(selfdeploy.STATE_KEY, {
            **kept, "failed": result.target, "at": now, "result": outcome, "fix_job": job_id,
            "reverted": reverted})
        if not reverted:
            await self.records.state_set("city_update_notice", {
                "message": f"Self-deploy failed and /srv/city/app could not go back to {result.previous[:10]}: {out[-200:]}"})
        return True

    async def nightly(self) -> None:
        today = datetime.now(UTC).date().isoformat()
        tries = int((await self.records.state_get(NIGHTLY_KEY) or {}).get("tries") or 0) + 1
        await self.records.state_set(NIGHTLY_KEY, {"date": today, "started": datetime.now(UTC).isoformat(),
                                                   "tries": tries})
        log.info("nightly run")
        steps = [("scan", lambda: scan.scan(self.docker, self.records, "nightly", log=log.info)),
                 ("backup", self.backup),
                 ("releases", self.check_releases)]
        update_result = None
        try:
            for name, step in steps:
                try:
                    await step()
                except Exception:  # noqa: BLE001 - one step failing must not stop the others
                    log.exception("nightly %s failed", name)
            if getattr(self.settings, "city_self_project", ""):
                deployed = await self.self_deploy()
                if deployed or not self.settings.security_auto_patch:
                    await self.records.state_set(NIGHTLY_KEY, {"date": today, "finished": datetime.now(UTC).isoformat()})
                    return
                raise _SkipSelfUpdate
            release = await self.records.state_get("city_release") or {}
            update_result = await selfupdate.apply(
                self.settings.city_update_repo, release, mode=self.settings.city_update_mode,
                paused=bool(await self.records.city_paused()), patch_running=bool(await self.records.patch_running()))
            for line in update_result.lines:
                log.info("%s", line)
            await self.records.state_set("city_update_notice", {"message": update_result.notice} if update_result.notice else {})
            if update_result.notice and not self.settings.security_auto_patch:
                run_id = await self.records.patch_start("nightly city self-update check")
                await self.records.patch_update(run_id, [], "\n".join(update_result.lines), "nothing")
        except _SkipSelfUpdate:
            pass                       # self-deploy is on and found nothing: only the ordinary nightly patch
        except Exception:
            log.exception("nightly city self-update failed")
        if self.settings.security_auto_patch or (update_result and update_result.applied):
            try:
                nightly_result = await self.patch({"force": True, "all_or_nothing": True} if update_result and update_result.applied else {},
                                 "city release auto-update" if update_result and update_result.applied else "nightly",
                                 initial_log=update_result.lines if update_result else None)
                if nightly_result in ("failed", "rolled_back") and not (update_result and update_result.applied):
                    from city import autofix      # a self-deploy failure already files its own job
                    tail = await self.records.patch_log_last() or ""
                    await autofix.file(self.records, self.settings, {
                        "key": "patch:nightly", "title": f"Fix the nightly patch run ({nightly_result})",
                        "goal": ("The nightly patch run of the city's images ended " + nightly_result + ". Find the "
                                 "cause in the log below (a test on the throwaway stack, an image build, a rollout) "
                                 "and fix it in the city, or say it was transient."),
                        "context": "Last lines of the patch run's log:\n\n" + tail[-5000:]})
            except Exception:
                log.exception("nightly patch failed")
        await self.records.state_set(NIGHTLY_KEY, {"date": today, "finished": datetime.now(UTC).isoformat()})

    async def do(self, task: dict) -> None:
        kind, options = task["kind"], task.get("options") or {}
        who = task.get("requested_by") or "admin"
        service = str(options.get("service") or "") if kind == "restart" else ""
        log.info("task %s: %s (%s)", task["id"], kind, who)
        if kind == "full_stop":
            await self.full_stop(task)
            return
        try:
            if kind == "scan":
                summary = await scan.scan(self.docker, self.records, f"asked by {who}", log=log.info)
                ok, err = "error" not in summary, summary.get("error")
            elif kind == "patch":
                result = await self.patch(options, f"asked by {who}", task_id=task["id"])
                ok, err = result in ("ok", "nothing", "refused", "rolled_back"), None if result != "failed" else "failed"
            elif kind == "rollback":
                result = await self.rollback_last(who)
                ok, err = result == "ok", None if result == "ok" else result
            elif kind == "backup":
                ok = await self.backup() is not None
                err = None if ok else "the backup failed (see the Security page)"
            elif kind == "restart":
                if who != "watchdog":
                    ok, err = False, "ordinary service restarts are owned by the dispatcher"
                    await self.records.stask_finish(task["id"], ok, err)
                    return
                project = self.settings.compose_project
                found = [c for c in await self.docker.list(f"com.docker.compose.project={project}")
                         if service_of(c) == service]
                if not found:
                    ok, err = False, f"no container for the service {service!r}"
                else:
                    ok, err = True, None
                    watchdog = who == "watchdog"
                    state = (await self.records.state_get("watchdog_unhealthy")) or {}
                    pending = state.get(service) or {}
                    if watchdog and pending.get("phase") != "restart_requested":
                        log.info("watchdog restart skipped: no longer pending for service %s", service)
                    elif watchdog and not await self._service_unhealthy(found):
                        await self._watchdog_restart_state(service, None)
                        log.info("watchdog restart skipped: service %s recovered before the task ran", service)
                    elif watchdog and service == "planner" and int(pending.get("checks", 0)) < 3 \
                            and await self._planner_session_active():
                        await self._watchdog_restart_state(service, "deferred")
                        log.info("watchdog planner restart deferred: admin session became active")
                    else:
                        for container in found:
                            await self.docker.restart(container["Id"])
                        if watchdog:
                            await self._watchdog_restart_state(service, "post_restart")
                        await self.records.event(None, None, "service restarted",
                                                 {"service": service, "by": who})
                        log.info("restarted service %s once (%s)", service, who)
                if not ok and who == "watchdog":
                    await self._watchdog_restart_state(service, "restart_failed", err)
            else:
                ok, err = False, f"unknown task {kind}"
        except Exception as exc:  # noqa: BLE001
            log.exception("task %s failed", task["id"])
            ok, err = False, f"{type(exc).__name__}: {exc}"
            if kind == "patch":
                await self._fail_worker_rebuild_task(task["id"], err)
            if kind == "restart" and who == "watchdog":
                await self._watchdog_restart_state(service, "restart_failed", err)
        await self.records.stask_finish(task["id"], ok, err)

    async def _service_unhealthy(self, containers: list[dict]) -> bool:
        for container in containers:
            info = await self.docker.inspect(container["Id"]) or {}
            state = info.get("State") or {}
            if state.get("Status") != "running" or (state.get("Health") or {}).get("Status") \
                    not in ("healthy", None, "starting"):
                return True
        return False

    async def _planner_session_active(self) -> bool:
        from city.tester.health import planner_session_active

        return await planner_session_active(self.settings)

    async def _watchdog_restart_state(self, service: str, phase: str | None, error: str | None = None) -> None:
        state = (await self.records.state_get("watchdog_unhealthy")) or {}
        entry = state.get(service)
        if not entry or entry.get("phase") != "restart_requested":
            return
        if phase is None:
            state.pop(service, None)
        else:
            entry.update({"phase": phase, "stopped": phase == "restart_failed"})
            if phase == "post_restart":
                entry["checks"] = 0
                entry["restart_requested"] = True
            elif phase == "deferred":
                entry["restart_requested"] = False
            if error:
                entry["error"] = error[:500]
            state[service] = entry
        await self.records.state_set("watchdog_unhealthy", state)

    async def patch(self, options: dict, trigger: str, initial_log: list[str] | None = None,
                    *, task_id: int | None = None) -> str:
        run = patch.PatchRun(self.docker, self.records, trigger=trigger, force=bool(options.get("force")),
                             only=options.get("only") or None, drill_break=options.get("drill_break") or None,
                             require_report=self.settings.security_require_report,
                             keep_canary=bool(options.get("keep_canary")),
                             all_or_nothing=bool(options.get("all_or_nothing")), initial_log=initial_log,
                             settings=self.settings)
        result = await run.run()
        self.last_run = run.run_id
        log.info("patch run %s: %s", run.run_id, result)
        await self._record_worker_rebuilds(run, result, task_id=task_id)
        if run.self_updating:
            log.info("a helper replaces this container now: the next scan is the next night's")
        elif result in ("ok", "rolled_back"):
            try:
                await scan.scan(self.docker, self.records, f"after patch run #{run.run_id}", log=log.info)
            except Exception:  # noqa: BLE001
                log.exception("scan after the patch run failed")
        return result

    async def _record_worker_rebuilds(self, run: patch.PatchRun, result: str, *, task_id: int | None = None) -> None:
        if not hasattr(self.records, "state_get"):
            return
        state = await self.records.state_get(WORKER_REBUILD_KEY) or {}
        images = dict(state.get("images") or {})
        if not images:
            return
        by_image = {item.get("image"): item for item in run.items if item.get("image")}
        changed = False
        for img_name, entry in list(images.items()):
            if not isinstance(entry, dict):
                continue
            item = by_image.get(img_name)
            if item is None and not (task_id is not None and entry.get("task_id") == task_id):
                continue
            updated = dict(entry)
            if run.run_id is not None:
                updated["run_id"] = run.run_id
            if item and item.get("result") == "rolled_out":
                updated["status"] = "done"
                updated.pop("error", None)
            else:
                why = ((item or {}).get("why")
                       or f"patch run #{run.run_id} ended {(item or {}).get('result') or result}")
                updated["status"] = "failed"
                updated["error"] = str(why)[:500]
            if updated != entry:
                images[img_name] = updated
                changed = True
        if changed:
            await self.records.state_set(WORKER_REBUILD_KEY, {"images": images})

    async def _fail_worker_rebuild_task(self, task_id: int, error: str) -> None:
        if not hasattr(self.records, "state_get"):
            return
        state = await self.records.state_get(WORKER_REBUILD_KEY) or {}
        images = dict(state.get("images") or {})
        changed = False
        for img_name, entry in list(images.items()):
            if isinstance(entry, dict) and entry.get("task_id") == task_id:
                images[img_name] = {**entry, "status": "failed", "error": str(error)[:500]}
                changed = True
        if changed:
            await self.records.state_set(WORKER_REBUILD_KEY, {"images": images})

    async def _fail_interrupted_worker_rebuilds(self) -> None:
        if not hasattr(self.records, "state_get"):
            return
        state = await self.records.state_get(WORKER_REBUILD_KEY) or {}
        images = dict(state.get("images") or {})
        changed = False
        for img_name, entry in list(images.items()):
            if not isinstance(entry, dict) or entry.get("status") != "requested":
                continue
            tid = entry.get("task_id")
            task = await self.records.stask_get(int(tid)) if tid and hasattr(self.records, "stask_get") else None
            if task and task["status"] in ("failed", "cancelled"):
                images[img_name] = {**entry, "status": "failed",
                                    "error": str(task.get("error") or "interrupted by a restart")[:500]}
                changed = True
        if changed:
            await self.records.state_set(WORKER_REBUILD_KEY, {"images": images})

    async def backup(self):
        return await backups.backup(self.docker, self.records, daily=self.settings.security_keep_backups,
                                    weekly=self.settings.security_keep_weekly_backups,
                                    monthly=self.settings.security_keep_monthly_backups, log=log.info)

    async def check_releases(self) -> list[dict]:
        images = await scan.city_images()
        version = ""
        try:
            r = await self.docker._req("GET", "/version")
            version = r.json().get("Version", "")
        except Exception:  # noqa: BLE001
            pass
        rows = await releases.check(images, self.records, version, log=log.info)
        from city.version import city_version

        current = city_version().get("version", "dev")
        async with httpx.AsyncClient(headers=releases.UA, timeout=30, follow_redirects=True) as client:
            city_release = await releases.check_city_release(
                client, self.settings.city_update_repo, current, datetime.now(UTC), log=log.info)
        if city_release:  # Jsonb cannot hold datetimes
            city_release = {k: v.isoformat() if isinstance(v, datetime) else v for k, v in city_release.items()}
        await self.records.state_set("city_release", city_release or {})
        return rows

    async def rollback_last(self, who: str) -> str:
        """Put every service of the last successful patch run back on <image>:previous."""
        last = next((r for r in await self.records.patch_runs(20) if r["result"] == "ok"), None)
        if not last:
            return "no successful patch run to roll back"
        run = patch.PatchRun(self.docker, self.records, trigger=f"rollback of #{last['id']} asked by {who}")
        run.run_id = await self.records.patch_start(run.trigger)
        result = "ok"
        try:
            clone, _ = await clean_clone(log=run.log)
            compose = Compose(clone)
            by_name = {img.name: img for img in cat.catalog(await compose.config())}
        except Exception as exc:
            run.log(f"error: {type(exc).__name__}: {exc}")
            await run.flush("failed", force=True)      # never leave the run open: it would hold the others
            raise
        await run._pause_claims()
        try:
            for item in last["images"]:
                img = by_name.get(item.get("image"))
                if not img or item.get("result") != "rolled_out":
                    continue
                services = [s for s in img.services if s != cat.SELF]
                run.items.append({"image": img.name, "services": services, "reasons": [f"rollback of #{last['id']}"],
                                  "result": "pending"})
                ok = await run.rollback_image(compose, img, services)
                if not services and not ok:      # worker images keep no previous build: say it, it is no failure
                    run.items[-1].update(result="skipped", why="no previous build is kept for this image")
                    continue
                run.items[-1]["result"] = "rolled_back" if ok else "failed"
                result = result if ok else "failed"
        finally:
            await run._resume_claims()
            await run.flush("rolled_back" if result == "ok" else "failed", force=True)
        from city.security import report
        report.request("rollback", f"Patch run #{last['id']} rolled back by {who}: {result}.")
        return result


def heartbeat_age() -> float | None:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime
    except OSError:
        return None
