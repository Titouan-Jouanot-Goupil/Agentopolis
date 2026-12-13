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

from city.security import backup as backups
from city.security import images as cat
from city.security import patch, releases, scan, selfupdate
from city.security.compose import Compose, clean_clone
from city.workers.files import WORKER_REBUILD_KEY

log = logging.getLogger("city.security")
HEARTBEAT = Path("/tmp/security-heartbeat")
NIGHTLY_KEY = "security_nightly"
NIGHTLY_WINDOW = timedelta(hours=3)       # a night missed (VM off) waits for the next one
KINDS = ("scan", "patch", "rollback", "backup")   # its share of security_tasks; the tester takes the rest


def nightly_due(now: datetime, at: str, last_date: str | None) -> bool:
    hh, mm = (int(x) for x in at.split(":"))
    start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return start <= now < start + NIGHTLY_WINDOW and last_date != start.date().isoformat()


class SecurityService:
    def __init__(self, settings, records, docker):
        self.settings, self.records, self.docker = settings, records, docker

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
        if task:
            await self.do(task)
            return True
        last = await self.records.state_get(NIGHTLY_KEY)
        if nightly_due(datetime.now(UTC), self.settings.security_nightly_utc, (last or {}).get("date")):
            await self.nightly()
            return True
        return False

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
        await patch.finish_self_update(self.records, log=log.info)

    async def nightly(self) -> None:
        today = datetime.now(UTC).date().isoformat()
        await self.records.state_set(NIGHTLY_KEY, {"date": today, "started": datetime.now(UTC).isoformat()})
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
        except Exception:
            log.exception("nightly city self-update failed")
        if self.settings.security_auto_patch or (update_result and update_result.applied):
            try:
                await self.patch({"force": True} if update_result and update_result.applied else {},
                                 "city release auto-update" if update_result and update_result.applied else "nightly",
                                 initial_log=update_result.lines if update_result else None)
            except Exception:
                log.exception("nightly patch failed")
        await self.records.state_set(NIGHTLY_KEY, {"date": today, "finished": datetime.now(UTC).isoformat()})

    async def do(self, task: dict) -> None:
        kind, options = task["kind"], task.get("options") or {}
        who = task.get("requested_by") or "admin"
        log.info("task %s: %s (%s)", task["id"], kind, who)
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
            else:
                ok, err = False, f"unknown task {kind}"
        except Exception as exc:  # noqa: BLE001
            log.exception("task %s failed", task["id"])
            ok, err = False, f"{type(exc).__name__}: {exc}"
            if kind == "patch":
                await self._fail_worker_rebuild_task(task["id"], err)
        await self.records.stask_finish(task["id"], ok, err)

    async def patch(self, options: dict, trigger: str, initial_log: list[str] | None = None,
                    *, task_id: int | None = None) -> str:
        run = patch.PatchRun(self.docker, self.records, trigger=trigger, force=bool(options.get("force")),
                             only=options.get("only") or None, drill_break=options.get("drill_break") or None,
                             require_report=self.settings.security_require_report,
                             keep_canary=bool(options.get("keep_canary")), initial_log=initial_log)
        result = await run.run()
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
        clone, _ = await clean_clone(log=run.log)
        compose = Compose(clone)
        by_name = {img.name: img for img in cat.catalog(await compose.config())}
        result = "ok"
        await run._pause_claims()
        try:
            for item in last["images"]:
                img = by_name.get(item.get("image"))
                if not img or item.get("result") != "rolled_out":
                    continue
                services = [s for s in img.services if s != cat.SELF]
                run.items.append({"image": img.name, "services": services, "reasons": [f"rollback of #{last['id']}"],
                                  "result": "pending"})
                await run.rollback_image(compose, img, services)
                states = [await run.healthy(s, timeout=120) for s in services]
                ok = all(s[0] for s in states)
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
