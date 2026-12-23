"""The tester's loop (`city-tester run`).

Runs each test when it is due (settings tester_*), and what the Security page
or the CLI asks for (security_tasks of the tester's kinds). "Pause tests" on
the Security page stops the running test at once (it cleans up after itself)
and holds every other one until tests are resumed.

After every boot of the VM it checks the city came back by itself and that the
shutdown and boot reports were pushed: the reboot drill, whoever rebooted.

Every 15 s it also watches the City page's live state: a service down, or a
worker in error, for more than incident_minutes sends one incident report
(city.tester.incidents).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from city.config import WEEKDAYS
from city.tester import attack, drills, health, layout, restore, review, scanners, website
from city.tester.incidents import IncidentWatch
from city.tester.run import PAUSED_KEY, TestRun, city_busy, sync_findings, wait_healthy
from city.web.i18n import tr
from city.web.localtime import utc_time

log = logging.getLogger("city.tester")
HEARTBEAT = Path("/tmp/tester-heartbeat")
KINDS = ("health", "website", "passive", "attack", "drills", "restore", "review", "layout")
SCHEDULE_KEY = "tester_schedule"
BOOT_KEY = "tester_boot"
WINDOW = timedelta(hours=3)          # a daily or weekly test missed by more (VM off) waits for the next one
STATUS_REPORTS = Path(os.environ.get("CITY_STATUS_DIR", "/srv/city/status")) / "reports"
TITLES = {"health": "Health checks", "website": "Website checks", "passive": "ZAP baseline of the live site",
          "attack": "Attack scan on a throwaway copy", "drills": "Crash drills", "restore": "Backup restore test",
          "review": "Code review", "layout": "Layout of every page, in a browser"}


def schedule_text(kind: str, settings) -> str:
    day = tr({"mon": "Mondays", "tue": "Tuesdays", "wed": "Wednesdays", "thu": "Thursdays", "fri": "Fridays",
              "sat": "Saturdays", "sun": "Sundays"}[settings.tester_weekly_day])
    if not settings.tests_enabled:
        return tr("off (tests_enabled = false)")

    def weekly(at: str) -> str:
        return tr("{day} at {time}", day=day, time=utc_time(at))

    return {
        "health": tr("every {n} minutes", n=settings.tester_health_minutes),
        "website": tr("every {n} hours", n=settings.tester_website_hours),
        "passive": tr("daily at {time}", time=utc_time(settings.tester_passive_utc)) if settings.public_url
        else tr("off (no public_url)"),
        "attack": weekly(settings.tester_attack_utc),
        "drills": weekly(settings.tester_drills_utc) if settings.tester_drills else tr("off (tester_drills = false)"),
        "restore": weekly(settings.tester_restore_utc),
        "review": weekly(settings.tester_review_utc),
        "layout": tr("{when}, after the code review", when=weekly(settings.tester_review_utc)),
    }[kind]


def window_start(now: datetime, at: str) -> datetime:
    hh, mm = (int(x) for x in at.split(":"))
    return now.replace(hour=hh, minute=mm, second=0, microsecond=0)


def scheduled_at(kind: str, settings) -> str:
    """The daily or weekly time of a kind; the layout check follows the code review."""
    return getattr(settings, f"tester_{'review' if kind == 'layout' else kind}_utc")


def due(kind: str, now: datetime, settings, last_start: datetime | None, sched: dict) -> bool:
    """Is a scheduled run of this kind due now? sched holds the window date of the
    last scheduled run of each daily or weekly kind."""
    if kind == "health":
        return last_start is None or now - last_start >= timedelta(minutes=settings.tester_health_minutes)
    if kind == "website":
        return last_start is None or now - last_start >= timedelta(hours=settings.tester_website_hours)
    at = scheduled_at(kind, settings)
    if kind != "passive" and now.weekday() != WEEKDAYS.index(settings.tester_weekly_day):
        return False
    if kind == "passive" and not settings.public_url:
        return False
    if kind == "drills" and not settings.tester_drills:
        return False
    start = window_start(now, at)
    return start <= now < start + WINDOW and sched.get(kind) != start.date().isoformat()


def boot_time(stat: str = "/proc/stat") -> int | None:
    """The VM's boot time (the host's: /proc/stat is not namespaced)."""
    try:
        m = re.search(r"^btime (\d+)$", Path(stat).read_text(), re.M)
    except OSError:
        return None
    return int(m.group(1)) if m else None


class TesterService:
    def __init__(self, settings, records, docker):
        self.settings, self.records, self.docker = settings, records, docker
        self.current: TestRun | None = None

    async def run_forever(self) -> None:
        await self.recover()
        beat = asyncio.create_task(self.heartbeat())
        boot = asyncio.create_task(self.boot_check())
        watch = asyncio.create_task(IncidentWatch(self.settings, self.records).run())
        try:
            while True:
                try:
                    ran = await self.step()
                except Exception:  # noqa: BLE001 - one failing step must not stop the health checks
                    log.exception("tester step failed")
                    ran = False
                if not ran:
                    await asyncio.sleep(10)
        finally:
            beat.cancel()
            boot.cancel()
            watch.cancel()

    async def heartbeat(self) -> None:
        while True:
            HEARTBEAT.touch()
            await asyncio.sleep(15)

    async def recover(self) -> None:
        n = await self.records.tests_interrupted() + await self.records.stasks_interrupted(KINDS, "the tester")
        paused = await self.records.claims_paused()
        if paused and paused.get("reason") == "testing":
            await self.records.claims_resume()
            log.warning("job claims were held by an interrupted test: resumed")
        drills.FILL.unlink(missing_ok=True)
        if n:
            log.warning("closed %d test run(s) or task(s) interrupted by a restart", n)

    async def paused(self) -> dict | None:
        return await self.records.state_get(PAUSED_KEY)

    async def step(self) -> bool:
        if await self.paused():
            return False
        task = await self.records.stask_claim(KINDS)
        if task:
            who = task.get("requested_by") or "admin"
            log.info("task %s: %s (%s)", task["id"], task["kind"], who)
            result = await self.run_test(task["kind"], f"asked by {who}", task.get("options") or {})
            await self.records.stask_finish(task["id"], result != "failed",
                                            None if result != "failed" else "failed (see the test run)")
            return True
        if not self.settings.tests_enabled:
            return False
        now = datetime.now(UTC)
        last = await self.records.test_last()
        sched = (await self.records.state_get(SCHEDULE_KEY)) or {}
        for kind in KINDS:
            last_start = (last.get(kind) or {}).get("started_at")
            if not due(kind, now, self.settings, last_start, sched):
                continue
            if kind in ("attack", "drills") and await city_busy(self.records):
                continue                                   # a patch run: try again in a moment
            if kind in ("passive", "attack", "drills", "restore", "review", "layout"):
                sched[kind] = window_start(now, scheduled_at(kind, self.settings)).date().isoformat()
                sched.pop("at", None)
                await self.records.state_set(SCHEDULE_KEY, sched)
            await self.run_test(kind, "schedule", {})
            return True
        return False

    async def run_test(self, kind: str, trigger: str, options: dict) -> str:
        run = await TestRun(self.records, kind, trigger).start()
        self.current = run
        log.info("test run %s: %s (%s)", run.run_id, kind, trigger)
        task = asyncio.create_task(self.execute(kind, run, options))
        flusher = asyncio.create_task(self.flush_loop(run))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=3)
                if not task.done() and await self.paused():
                    run.log("tests paused on the Security page: stopping now")
                    task.cancel()
            try:
                result = task.result()
            except asyncio.CancelledError:
                result = "skipped"
                run.summary["stopped"] = "tests paused"
            except Exception as exc:  # noqa: BLE001 - recorded in the run
                log.exception("test run %s failed", run.run_id)
                run.log(f"error: {type(exc).__name__}: {exc}")
                run.summary["error"] = f"{type(exc).__name__}: {exc}"
                result = "failed"
        finally:
            flusher.cancel()
            self.current = None
        result = await run.finish(result)
        log.info("test run %s: %s", run.run_id, result)
        try:                                     # failures become fix jobs (city/autofix.py)
            from city import autofix
            await autofix.consider(self.records, self.settings, kind, result, run.summary, "\n".join(run.lines),
                                   run.findings)
        except Exception:                        # noqa: BLE001
            log.exception("autofix failed")
        return result

    async def flush_loop(self, run: TestRun) -> None:
        while True:
            await asyncio.sleep(4)
            try:
                await run.flush()
            except Exception:  # noqa: BLE001 - the database restarts in a drill
                pass

    async def execute(self, kind: str, run: TestRun, options: dict) -> str | None:
        """None: the result follows from the findings."""
        if kind == "health":
            await health.check(self, run)
        elif kind == "website":
            await website.check(self, run, tls=options.get("tls", True), all_ports=options.get("ports", True))
        elif kind == "passive":
            if not self.settings.public_url:
                run.log("public_url is not set: nothing to scan")
                return "skipped"
            run.summary["zap"] = await scanners.zap_baseline(run, self.settings.public_url)
            if "error" in run.summary["zap"]:
                return "failed"
        elif kind == "attack":
            busy = await city_busy(self.records)
            if busy:
                run.log(f"not now: {busy}")
                return "skipped"
            await self.records.claims_pause("testing", f"attack scan (test run #{run.run_id})")
            try:
                await attack.attack(self, run)
            finally:
                paused = await self.records.claims_paused()
                if paused and paused.get("reason") == "testing":
                    await self.records.claims_resume()
        elif kind == "drills":
            names = [n for n in options.get("only") or [] if n in drills.DRILLS] or None
            return await drills.run_drills(self, run, names)
        elif kind == "restore":
            await restore.restore(self, run)
        elif kind == "review":
            await review.review(self, run)
        elif kind == "layout":
            if await layout.check(self, run) == "failed":
                return "failed"
        else:
            run.log(f"unknown test {kind}")
            return "failed"
        source = kind
        scope = None
        if kind == "website" and not (options.get("tls", True) and options.get("ports", True)):
            # a partial website check resolves only what it looked at
            scope = ["header:", "cookie:", "auth:", "outside:"] + (["tls:"] if options.get("tls", True) else []) \
                + (["port:"] if options.get("ports", True) else [])
        await sync_findings(self.records, source, run.findings, scope=scope, log=run.log)
        return None

    async def boot_check(self) -> None:
        """After a boot (the reboot drill, or any reboot): the city back by itself
        within 10 minutes, and the shutdown and boot reports pushed."""
        btime = boot_time()
        last = await self.records.state_get(BOOT_KEY)
        if btime is None or (last and last.get("btime") == btime):
            return
        await self.records.state_set(BOOT_KEY, {"btime": btime})
        if last is None:
            return                                   # the tester's first start: nothing to compare
        run = await TestRun(self.records, "drill:reboot", "boot").start()
        run.summary["expected"] = drills.EXPECTED["reboot"]
        booted = datetime.fromtimestamp(btime, UTC)
        run.log(f"the VM booted at {booted:%Y-%m-%d %H:%M} UTC")
        ok, bad = await wait_healthy(self.docker, max(0.0, 600 - (time.time() - btime)) + 30, log=run.log)
        run.summary["healthy"] = ok
        found = {"shutdown": False, "boot": False}
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline and not all(found.values()):
            for kind in found:
                found[kind] = any(self.report_near(kind, booted))
            await asyncio.sleep(10)
        run.summary["reports"] = found
        for kind, seen in found.items():
            run.log(f"{kind} report: {'found' if seen else 'missing'}")
        if not ok:
            run.log("not healthy 10 minutes after the boot: " + "; ".join(bad))
        await run.finish("ok" if ok and all(found.values()) else "failed")

    def report_near(self, kind: str, booted: datetime):
        """Report files of this kind written within an hour of the boot."""
        before = booted - timedelta(hours=1)
        for year, month in sorted({(booted.year, booted.month), (before.year, before.month)}):
            folder = STATUS_REPORTS / f"{year:04d}" / f"{month:02d}"
            if not folder.is_dir():
                continue
            for p in sorted(folder.glob(f"*-{kind}.md")):
                m = re.match(r"(\d{2})-(\d{2})(\d{2})", p.name)
                if not m:
                    continue
                # report names are in UTC: DD-HHMM-kind.md
                try:
                    at = datetime(year, month, int(m[1]), int(m[2]), int(m[3]), tzinfo=UTC)
                except ValueError:
                    continue
                if abs((at - booted).total_seconds()) < 3600:
                    yield p


def heartbeat_age() -> float | None:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime
    except OSError:
        return None
