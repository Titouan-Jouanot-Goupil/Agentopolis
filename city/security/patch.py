"""A patch run: rebuild the images that need it, test them, roll them out one
service at a time, and go back to the previous image on any failure.

1. Assess each image: a newer base image, fixable vulnerabilities, or forced.
2. Build a candidate (`<image>:candidate`) from a clean clone of HEAD, with a
   fresh base (--pull --no-cache) and `apt-get upgrade`; pip only takes
   releases older than 7 days unless a Critical fix needs one now.
3. Scan the candidate: refused if it has more Critical + High findings than
   the running image; dropped if its packages are the same (nothing to patch).
4. Test it: city-app and city-db on a throwaway stack (canary.yaml: smoke
   tests and the test suite), the other images with their tool checks.
5. Push the pre-flight report (wait up to 2 minutes, or postpone unless the run
   carries a Critical fix), pause job claims, let running jobs hand off.
6. Replace services one at a time (`docker compose up -d <service>`), each
   waiting for its health check; the website also gets its smoke tests. On a
   failure: back to `<image>:previous`, an incident report, and no further
   rollouts in this run.
7. Resume claims, push the result report. The security service replaces
   itself last, through a helper container running its previous image.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from city.security import diskclean
from city.security import images as cat
from city.security import report, smoke, trivy
from city.security.compose import PROJECT, WORKDIR, Compose, changed_between, clean_clone, run

CANARY_PROJECT = "city-canary"
HEALTH_TIMEOUT = 240            # seconds for a replaced service to turn healthy
JOB_WAIT = 600                  # seconds for running jobs to hand off
TEST_WAIT = 3600                # seconds to let a running drill or attack scan (claims held for "testing") end
TEST_POLL = 10
FLUSH_INTERVAL = 5              # seconds between database snapshots of a running patch
WEB = os.environ.get("CITY_WEB_URL", "http://web:3032/city")
SELF_UPDATE_FILE = WORKDIR / "self-update.json"
BREAK_ENTRYPOINT = ["sh", "-c", "echo 'drill: a deliberately broken image' >&2; exit 1"]
PREVIOUS_MAX_AGE_DAYS = 0       # :previous worker images with a newer :latest are removed after each run (0: at once)
DISK_LOW_KEY = "patch_disk_low"  # state key set when a run was refused for low disk space


STAGE_BASES_KEY = "stage_bases"  # city_state: {image: {base of an earlier stage: the build it was made with}}
LIVE_KEY = "live_commit"         # the commit of the last patch run that rolled out city-app

class PatchError(Exception):
    pass


async def _buildx_prune_flag() -> str:
    """Return the right size-cap flag for `docker builder prune`.

    Buildx 0.12 / Docker 25 added --max-used-space; older versions use --keep-storage.
    We try --max-used-space first; if the help text does not mention it we fall back.
    """
    try:
        code, out = await run(["docker", "buildx", "prune", "--help"], timeout=10)
        if "--max-used-space" in out:
            return "--max-used-space"
        return "--keep-storage"
    except Exception:  # noqa: BLE001 - offline / no buildx
        return "--max-used-space"


def now() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S")


# A download that fails this way says nothing about the image: worth one more try.
NETWORK_BLIP_RE = re.compile(r"temporary failure in name resolution|temporary failure resolving|connection reset by peer"
                             r"|tls handshake timeout|i/o timeout|connection timed out|\b50[234] (?:bad gateway|service"
                             r" unavailable|gateway time-?out)", re.I)
BLIP_WAIT = 30


ROLLBACK_NOTE = ("Each image's previous build stays tagged <image>:previous; a failed service returns to it"
                 " automatically, and the Security page can roll the whole run back.")


class PatchRun:
    def __init__(self, docker, records, *, trigger: str, force: bool = False, only: list[str] | None = None,
                 drill_break: str | None = None, require_report: bool = True, keep_canary: bool = False, all_or_nothing: bool = False,
                 initial_log: list[str] | None = None, settings=None):
        self.docker, self.records = docker, records
        self.trigger, self.force, self.only = trigger, force, set(only or [])
        self.drill_break = drill_break
        self.require_report = require_report
        self.keep_canary = keep_canary
        # A deploy of one commit (self-deploy, a city release): every image or none. Without it, an
        # ordinary run rolls out the images that passed and still ends "rolled_back" for the others.
        self.all_or_nothing = all_or_nothing
        self.settings = settings
        self.lines: list[str] = []
        for line in initial_log or []:
            self.log(line)
        self.items: list[dict] = []
        self.stage_bases: dict[str, dict[str, str]] = {}      # image -> {earlier stage's base: its build}
        self.run_id: int | None = None
        self._flushed = 0.0
        self._flush_lock = asyncio.Lock()
        self._flush_task: asyncio.Task | None = None
        self.probe = WebProbe()
        self._self_update: tuple | None = None
        self.self_updating = False      # a helper replaces this container right after the run

    # ---------- log ----------

    def log(self, line: str) -> None:
        for part in str(line).splitlines() or [""]:
            self.lines.append(f"{now()} {part}")
        del self.lines[:-3000]

    async def flush(self, result: str | None = None, force: bool = False) -> None:
        if self.run_id is None:
            return
        async with self._flush_lock:
            if not force and result is None and time.monotonic() - self._flushed < FLUSH_INTERVAL:
                return
            await self.records.patch_update(self.run_id, self.items, "\n".join(self.lines), result)
            self._flushed = time.monotonic()

    async def _flush_while_running(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL)
            try:
                await self.flush(force=True)
            except Exception as exc:  # noqa: BLE001 - the database restarts when city-db is replaced
                self.log(f"could not save the log just now: {type(exc).__name__}")

    async def _stop_periodic_flush(self) -> None:
        if self._flush_task is None:
            return
        self._flush_task.cancel()
        try:
            await self._flush_task
        except asyncio.CancelledError:
            pass
        self._flush_task = None

    async def _note(self, write) -> None:
        """A note for later runs: its failure is said, and never fails this one."""
        try:
            await write
        except Exception as exc:                 # noqa: BLE001
            self.log(f"a note for the next runs could not be saved: {exc}")

    async def incident(self, message: str, rollback: str | None = None) -> None:
        report.request("incident", message, rollback)
        from city.notify_push import push_all

        await push_all(
            self.records, "Security alert", "A patch run failed; see the Security page", "/city/security"
        )

    # ---------- the run ----------

    async def run(self) -> str:
        self.run_id = await self.records.patch_start(self.trigger)
        self._flush_task = asyncio.create_task(self._flush_while_running())
        result = "failed"
        try:
            result = await self._run()
        except Exception as exc:  # noqa: BLE001 - recorded in the run
            self.log(f"error: {type(exc).__name__}: {exc}")
            await self._resume_claims()
            done = [f"{i['image']} {i['result'].replace('_', ' ')}" for i in self.items
                    if i.get("result") in ("rolled_out", "rolled_back", "ready_self")]
            await self.incident(f"Patch run #{self.run_id} failed: {exc}"
                                + (f" (already done: {', '.join(done)})" if done else ""),
                                "Nothing was replaced after the error; previous images are tagged <image>:previous.")
        finally:
            try:
                self.probe.stop()
                await self.cleanup()
                if self.probe.total:
                    self.log(f"website probes during the run: {self.probe.failed} failed of {self.probe.total}"
                             f" (longest outage {self.probe.longest:.0f} s)")
            finally:
                try:
                    await self._stop_periodic_flush()
                finally:
                    await self.flush(result)
        if result == "ok" and getattr(self, "sha", None) and any(
                i.get("image") == "city-app" and i.get("result") == "rolled_out" for i in self.items):
            # what self-publish offers once it has run without problems
            await self._note(self.records.state_set(LIVE_KEY, {
                "commit": self.sha, "at": datetime.now(UTC).isoformat(), "run": self.run_id}))
        await self._note(self.remember_stage_bases())
        if self._self_update:
            # last of all: the helper stops this container a few seconds later
            await self.self_update(*self._self_update, result)
        return result

    async def _run(self) -> str:
        """Plan, prepare every candidate, announce, then replace the images one by one."""
        clone, sha = await clean_clone(log=self.log)
        self.sha = sha
        self.log(f"building from a clean clone of the repo at {sha[:10]}")
        compose = Compose(clone)
        catalog = cat.catalog(await compose.config())
        self.probe.start()
        plan = await self.plan(catalog)
        if not plan:
            self.log("nothing to patch: every image is on its current base with no fixable finding")
            return "nothing"

        # Pre-build free-space check: if below the minimum, clean up first; if still below, refuse.
        await self.check_disk_before_build()
        ready = []
        for img, item in plan:
            if await self.prepare(compose, img, item):
                ready.append((img, item))
            await self.flush()
        failed = [i for _, i in plan if i["result"] in ("failed", "rolled_back")]
        if failed:
            await self.say_failed(failed, ready)
            if self.all_or_nothing:
                return "rolled_back"
        if not ready:
            return "rolled_back" if failed else \
                ("refused" if any(i["result"] == "refused" for _, i in plan) else "nothing")
        if not await self.announce(ready):
            return "failed"
        return await self.roll_out(compose, catalog, ready, failed)

    async def plan(self, catalog: list[cat.CityImage]) -> list[tuple[cat.CityImage, dict]]:
        """The images with a reason to be rebuilt, among the ones asked for."""
        plan = []
        for img in catalog:
            if self.only and not ({img.name, img.build_service, *img.services} & self.only):
                continue
            reasons, critical = await self.assess(img)
            item = {"image": img.name, "services": img.services, "reasons": reasons, "result": "pending"}
            if self.drill_break and self.drill_break in (img.name, *img.services):
                reasons.append("drill: the candidate is broken on purpose")
                item["drill"] = True
            if reasons:
                item["critical"] = critical
                self.items.append(item)
                plan.append((img, item))
        await self.flush(force=True)
        return plan

    async def say_failed(self, failed: list[dict], ready: list[tuple[cat.CityImage, dict]]) -> None:
        stays = not ready or self.all_or_nothing
        await self.incident(f"Patch run #{self.run_id}: "
                            + ", ".join(f"{i['image']} ({i.get('why', '')})" for i in failed),
                            "Nothing was replaced: the running images stay." if stays else
                            "These keep their running image; the others are rolled out.")
        if self.all_or_nothing:
            for _, item in ready:
                item["result"], item["why"] = "skipped", "another image of this deploy failed"

    async def announce(self, ready: list[tuple[cat.CityImage, dict]]) -> bool:
        """The pre-flight report, pushed before anything is replaced. False: the run is postponed."""
        message = (f"Patch run #{self.run_id} will replace: "
                   + "; ".join(f"{i['image']} ({', '.join(i['reasons'])}) -> {', '.join(i['services']) or 'no service'}"
                               for _, i in ready)
                   + ". Expected downtime: a few seconds per service while it restarts"
                   + (", about 30 s for the database" if any("db" in i["services"] for _, i in ready) else "")
                   + "; job claims pause and running jobs hand off.")
        pushed, why = await report.wait_pushed(report.request("patch-pre", message, ROLLBACK_NOTE))
        if pushed:
            self.log("pre-flight report pushed")
        elif "no status reporter" in why or not self.require_report:
            self.log(f"pre-flight report not pushed ({why}): going on")
        elif any(i.get("critical") for _, i in ready):
            self.log(f"pre-flight report not pushed ({why}): going on anyway, the run carries a Critical fix")
        else:
            self.log(f"postponed: the pre-flight report was not pushed ({why})")
            for _, item in ready:
                item["result"] = "postponed"
            return False
        return True

    async def roll_out(self, compose: Compose, catalog: list[cat.CityImage],
                       ready: list[tuple[cat.CityImage, dict]], failed: list[dict]) -> str:
        """Replace the images while no job starts; the first one that fails stops the run."""
        rebuild_workers = any(img.name == "city-app" for img, _ in ready) \
            and await self.adapters_changed(compose.dir, self.sha)
        await self._pause_claims()
        result = "ok"
        reported = [i for _, i in ready]
        try:
            for img, item in ready:
                ok = await self.promote(compose, img, item)
                await self.flush(force=True)
                if not ok:
                    result = "rolled_back"
                    if self.all_or_nothing:
                        await self._undo(compose, [(g, i) for g, i in ready if i is not item])
                    break
            if result == "ok" and rebuild_workers:
                extra_items, extra_result = await self._rebuild_workers(compose, catalog, ready)
                reported.extend(extra_items)
                result = extra_result or result
        finally:
            await self._resume_claims()
        promoted = result == "ok"
        if promoted and failed:
            result = "rolled_back"               # not "ok": what failed must be seen, and never published
            reported.extend(failed)
        for _, item in ready:
            if item["result"] in ("pending", "tested"):
                item["result"] = "skipped"
        done = ", ".join(f"{i['image']}: {i['result']}" for i in reported)
        # The result report: a failed service already sent its incident report.
        report.request("patch-post", f"Patch run #{self.run_id} ended {result}: {done}.", ROLLBACK_NOTE)
        self_item = next((i for img, i in ready if img.name == "city-security" and i["result"] == "ready_self"), None)
        if self_item and promoted:
            self._self_update = (compose, self_item)      # started by run(), after the cleanup and the last flush
        return result

    async def _undo(self, compose: Compose, others: list[tuple[cat.CityImage, dict]]) -> None:
        """A deploy stopped half-way: the images it had already rolled out go back too, so the city
        never runs two commits at once."""
        for img, item in others:
            if item["result"] not in ("rolled_out", "ready_self"):
                continue
            services = [s for s in img.services if s != cat.SELF]
            self.log(f"{img.name}: going back too, the deploy stopped")
            if await self.rollback_image(compose, img, services):
                item["result"], item["why"] = "rolled_back", "another image of this deploy failed"
            else:
                item["result"], item["why"] = "failed", "could not go back: no healthy previous image"

    async def adapters_changed(self, repo: Path, new_sha: str) -> bool:
        """True when city-app:latest was built from a commit whose tree differs in city/adapters/."""
        if not await self.docker.image_inspect("city-app:latest"):
            return False
        code, out = await self.run_check("city-app:latest", ["cat", "/app/build.json"])
        if code != 0:
            return False
        try:
            data = json.loads(out)
        except ValueError:
            return False
        old_sha = str((data if isinstance(data, dict) else {}).get("commit") or "")
        if not re.fullmatch(r"[0-9a-f]{7,40}", old_sha):
            return False
        changed = await changed_between(repo, old_sha, new_sha, "city/adapters/")
        if changed:
            self.log(f"city/adapters/ changed between {old_sha[:10]} and {new_sha[:10]}: "
                     "existing worker images will be rebuilt after city-app rolls out")
        return changed

    async def _rebuild_workers(self, compose: Compose, catalog: list[cat.CityImage],
                               ready: list[tuple[cat.CityImage, dict]]) -> tuple[list[dict], str | None]:
        """Rebuild every existing city-worker-* image not already rolled out in this run."""
        rolled = {img.name for img, item in ready if item.get("result") == "rolled_out"}
        by_image = {item["image"]: item for item in self.items}
        added: list[dict] = []
        failed: list[dict] = []
        refused: list[dict] = []
        for img in catalog:
            if not img.name.startswith("city-worker-") or img.name in rolled:
                continue
            if await self.docker.image_inspect(img.tag) is None:
                continue
            item = by_image.get(img.name)
            if item is not None:
                if "city/adapters changed" not in item["reasons"]:
                    item["reasons"].append("city/adapters changed")
                item["result"] = "pending"
                item.pop("why", None)
            else:
                item = {"image": img.name, "services": img.services,
                        "reasons": ["city/adapters changed"], "result": "pending"}
                self.items.append(item)
            added.append(item)
            self.log(f"{img.name}: rebuilding after city-app rollout (city/adapters changed)")
            ok = await self.prepare(compose, img, item)
            if ok:
                ok = await self.promote(compose, img, item)
            await self.flush(force=True)
            if not ok:
                if item["result"] == "refused":
                    refused.append(item)
                else:
                    failed.append(item)
        if failed:
            report.request("incident", f"Patch run #{self.run_id}: "
                           + ", ".join(f"{i['image']} ({i.get('why', '')})" for i in failed),
                           "The previous worker images stay.")
            return added, "rolled_back"
        if refused:
            return added, "refused"
        return added, None

    # ---------- 1. assess ----------

    async def assess(self, img: cat.CityImage) -> tuple[list[str], bool]:
        """(reasons to rebuild, carries a Critical fix that skips the pip cool-down)."""
        current = await self.docker.image_inspect(img.tag)
        if current is None:
            if self.only:
                self.log(f"{img.name}: not built yet, building")
                return ["not built yet"], False
            self.log(f"{img.name}: not built here yet, skipped")
            return [], False
        reasons: list[str] = []
        if self.force:
            reasons.append("forced")
        if img.base:
            try:
                await self.docker.pull(img.base)
                base = await self.docker.image_inspect(img.base)
                if base and cat.outdated_base(current["RootFS"]["Layers"], base["RootFS"]["Layers"]):
                    reasons.append(f"newer base image {img.base}")
            except Exception as exc:  # noqa: BLE001 - offline registry: assess the rest
                self.log(f"{img.name}: could not check the base {img.base}: {exc}")
        reasons += await self.newer_stage_bases(img)
        open_rows = await self.records.vulns_open(img.component)
        fixable = trivy.fixable(open_rows)
        if fixable:
            reasons.append(f"{len(fixable)} fixable finding{'s' if len(fixable) != 1 else ''}")
        critical = any(r["severity"] == "CRITICAL" and r["kind"] == "python-pkg" for r in fixable)
        if reasons:
            self.log(f"{img.name}: rebuild ({', '.join(reasons)})")
        return reasons, critical

    async def newer_stage_bases(self, img: cat.CityImage) -> list[str]:
        """The images only an earlier stage starts from (Node.js, copied into the worker images): the
        final image does not hold their layers, so the city remembers which build of each it used."""
        others = [b for b in img.bases if b != img.base]
        if not others:
            return []
        used = (await self.records.state_get(STAGE_BASES_KEY) or {}).get(img.name) or {}
        now = {}
        for base in others:
            try:
                await self.docker.pull(base)
                now[base] = str((await self.docker.image_inspect(base) or {}).get("Id") or "")
            except Exception as exc:  # noqa: BLE001 - offline registry: assess the rest
                self.log(f"{img.name}: could not check the base {base}: {exc}")
        self.stage_bases[img.name] = {**used, **now}
        # Never seen before: what is there now is the reference, without a rebuild.
        return [f"newer base image {base}" for base, build in now.items() if used.get(base) not in (None, build)]

    async def remember_stage_bases(self) -> None:
        """After the run: an image that was to be rebuilt and was not keeps its old reference."""
        kept_old = {i["image"] for i in self.items if i.get("result") not in ("rolled_out", "ready_self",
                                                                              "self_update_started")}
        known = await self.records.state_get(STAGE_BASES_KEY) or {}
        fresh = {name: bases for name, bases in self.stage_bases.items() if name not in kept_old or name not in known}
        if fresh:
            await self.records.state_set(STAGE_BASES_KEY, {**{k: v for k, v in known.items() if k != "at"}, **fresh})

    # ---------- 2-4. build, scan and test a candidate ----------

    async def prepare(self, compose: Compose, img: cat.CityImage, item: dict) -> bool:
        candidate = img.tagged("candidate")
        item["candidate"] = candidate
        override = WORKDIR / "build" / f"candidate-{img.name}.json"
        override.write_text(json.dumps({"services": {img.build_service: {"image": candidate}}}))
        build = Compose(compose.dir, [*compose.files, override])
        args = [*cat.profile_args(), "build", "--pull", "--no-cache"]
        if item.get("critical"):
            args += ["--build-arg", "PIP_UPLOADED_PRIOR_TO="]
            self.log(f"{img.name}: a Critical fix: pip's 7-day cool-down is skipped for this build")
        self.log(f"{img.name}: building {candidate}")
        code, out = await build(*args, img.build_service, timeout=3600)
        if code != 0 and NETWORK_BLIP_RE.search(out[-6000:]):
            self.log(f"{img.name}: the network failed during the build: once more in {BLIP_WAIT} s")
            await asyncio.sleep(BLIP_WAIT)
            code, out = await build(*args, img.build_service, timeout=3600)
        if code != 0:
            return self.fail(item, "the build failed", out[-1500:], result="failed")
        if item.get("drill"):
            ok = await self.break_image(candidate)
            if not ok:
                return self.fail(item, "could not build the broken drill image", result="failed")

        old_exists = await self.docker.image_inspect(img.tag) is not None
        try:
            new = await trivy.scan_image(candidate)
            old = await trivy.scan_image(img.tag) if old_exists else None
        except trivy.TrivyError as exc:
            return self.fail(item, f"scan failed: {exc}", result="failed")
        new_rows = trivy.findings(new)
        if old is not None:
            old_rows = trivy.findings(old)
            item["findings"] = {"before": trivy.counts(old_rows), "after": trivy.counts(new_rows)}
            self.log(f"{img.name}: Critical+High {trivy.serious(old_rows)} -> {trivy.serious(new_rows)},"
                     f" all {len(old_rows)} -> {len(new_rows)}")
            # Only what a rebuild controls counts: a newer base may bring a newer pip whose
            # bundled libraries Trivy flags, while its own fixes (the interpreter) never show.
            before, after = trivy.serious(old_rows, rebuildable=True), trivy.serious(new_rows, rebuildable=True)
            pinned = (trivy.serious(new_rows) - after) - (trivy.serious(old_rows) - before)
            if pinned:
                self.log(f"{img.name}: {pinned:+d} of them in pinned tools or libraries bundled in pip, which no rebuild"
                         f" changes: not counted ({before} -> {after} in the packages a rebuild controls)")
            if after > before:
                return self.fail(item, f"refused: the new build has more Critical or High findings ({before} -> {after})",
                                 result="refused")
            base_reason = any(r.startswith("newer base") for r in item["reasons"])
            adapter_reason = "city/adapters changed" in item["reasons"]
            if not base_reason and not adapter_reason and not item.get("drill") and "forced" not in item["reasons"] \
                    and trivy.packages(new) == trivy.packages(old):
                item["result"] = "unchanged"
                item["why"] = "the new build has the same packages: the fixes are not released yet (or in cool-down)"
                self.log(f"{img.name}: unchanged packages, nothing to roll out")
                await self.docker.image_remove(candidate)
                return False
        else:
            item["findings"] = {"after": trivy.counts(new_rows)}
            self.log(f"{img.name}: Critical+High {trivy.serious(new_rows)}, all {len(new_rows)} (first build)")

        if img.name in cat.CANARY_IMAGES:
            ok, why = await self.canary(compose, img, candidate)
        else:
            ok, why = await self.tool_checks(img, candidate)
        if not ok:
            await self.docker.image_remove(candidate)
            return self.fail(item, why + "; the running image stays", result="rolled_back")
        item["result"] = "tested"
        return True

    def fail(self, item: dict, why: str, detail: str = "", *, result: str) -> bool:
        item["result"], item["why"] = result, why
        self.log(f"{item['image']}: {why}")
        if detail:
            self.log(detail)
        return False

    async def break_image(self, candidate: str) -> bool:
        """The drill: the candidate's main process fails at start; its tool checks
        (run with their own entrypoint) still pass, so only a real start shows it."""
        info = await self.docker.image_inspect(candidate) or {}
        user = (info.get("Config") or {}).get("User") or ""
        dockerfile = (f"FROM {candidate}\nENTRYPOINT {json.dumps(BREAK_ENTRYPOINT)}\nCMD []\n"
                      + (f"USER {user}\n" if user else ""))
        code, out = await run(["docker", "build", "-q", "-t", candidate, "-"], stdin=dockerfile.encode(),
                              timeout=300)
        self.log(f"drill: {candidate} now fails at start ({'ok' if code == 0 else out[-300:]})")
        return code == 0

    async def canary(self, compose: Compose, img: cat.CityImage, candidate: str) -> tuple[bool, str]:
        """The candidate on a throwaway stack: its own database, no port, no
        internet, no mount of live data. Smoke tests, then the test suite."""
        sdir = WORKDIR / "canary"
        sdir.mkdir(parents=True, exist_ok=True)
        for name in ("db_password", "session_key"):
            path = sdir / name
            path.write_text(secrets.token_urlsafe(32) + "\n")
            os.chmod(path, 0o640)
        env = {"CANARY_APP": candidate if img.name == "city-app" else "city-app:latest",
               "CANARY_DB": candidate if img.name == "city-db" else "city-db:latest",
               "CANARY_SECRETS": str(sdir)}
        canary = Compose(compose.dir, [compose.dir / "images" / "security" / "canary.yaml"], project=CANARY_PROJECT)
        self.log(f"{img.name}: throwaway stack with {env['CANARY_APP']} and {env['CANARY_DB']}")
        try:
            await canary("down", "-v", "--remove-orphans", timeout=120, env=env)
            code, out = await canary("up", "-d", "--wait", "--wait-timeout", "180", "--pull", "never",
                                     "db", "web", timeout=300, env=env)
            if code != 0:
                await self._canary_logs(canary, env)
                return False, "the throwaway stack did not start healthy"
            code, out = await canary("run", "--rm", "--pull", "never", "smoke", timeout=180, env=env,
                                     log=lambda line: self.log("  " + line))
            if code != 0:
                return False, "smoke tests failed on the throwaway stack"
            if img.name == "city-app":
                code, out = await canary("run", "--rm", "--pull", "never", "tests", timeout=1800, env=env)
                self.log("  " + (out.strip().splitlines() or ["(no output)"])[-1])
                if code != 0:
                    self.log(out[-3000:])
                    return False, "the test suite failed on the throwaway stack"
            return True, "ok"
        finally:
            if not self.keep_canary:
                await canary("down", "-v", "--remove-orphans", timeout=180, env=env)

    async def _canary_logs(self, canary: Compose, env: dict) -> None:
        _, out = await canary("logs", "--tail", "40", "--no-color", timeout=60, env=env)
        self.log(out[-3000:])

    async def tool_checks(self, img: cat.CityImage, candidate: str) -> tuple[bool, str]:
        for cmd in cat.TOOL_CHECKS.get(img.name, []):
            code, out = await self.run_check(candidate, cmd)
            self.log(f"{img.name}: {' '.join(cmd)} -> exit {code}: {out.strip().splitlines()[-1] if out.strip() else ''}")
            if code != 0:
                return False, f"check failed: {' '.join(cmd)}"
        return True, "ok"

    async def run_check(self, image: str, cmd: list[str], timeout: float = 120) -> tuple[int, str]:
        name = f"city-check-{secrets.token_hex(4)}"
        spec = {
            "Image": image, "Entrypoint": [cmd[0]], "Cmd": cmd[1:], "Env": ["HOME=/tmp"],
            "Labels": {"city.managed": "true", "city.role": "check"},
            "HostConfig": {"ReadonlyRootfs": True, "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"],
                           "Memory": 768 * 2**20, "PidsLimit": 256, "NetworkMode": "none",
                           "Tmpfs": {"/tmp": "exec,mode=1777"}},
        }
        cid = await self.docker.create(name, spec)
        try:
            await self.docker.start(cid)
            code = await self.docker.wait(cid, timeout=timeout)
            out, err = await self.docker.logs(cid)
            return code, out + err
        except Exception as exc:  # noqa: BLE001
            return 1, f"{type(exc).__name__}: {exc}"
        finally:
            await self.docker.remove(cid)

    # ---------- 5. claims ----------

    async def _pause_claims(self) -> None:
        paused = await self.records.claims_paused()
        if paused and paused.get("reason") == "testing":
            self.log(f"the tester holds the job queue ({paused.get('by')}): waiting for it to end")
            deadline = time.monotonic() + TEST_WAIT
            while paused and paused.get("reason") == "testing" and time.monotonic() < deadline:
                await asyncio.sleep(TEST_POLL)
                paused = await self.records.claims_paused()
            if paused and paused.get("reason") == "testing":
                self.log(f"still testing after {TEST_WAIT} s: the patch run goes first")
        await self.records.claims_pause("patching", f"patch run #{self.run_id}")
        self.log("job claims paused; running jobs hand off at their next step")
        deadline = time.monotonic() + JOB_WAIT
        while time.monotonic() < deadline:
            running = await self.records.jobs_claimed()
            if not running:
                return
            await asyncio.sleep(5)
        self.log(f"{len(running)} job(s) still running after {JOB_WAIT} s: going on (they come back by themselves)")

    async def _resume_claims(self) -> None:
        paused = await self.records.claims_paused()
        if paused and paused.get("reason") == "patching":
            await self.records.claims_resume()
            self.log("job claims resumed")

    # ---------- 6. roll out ----------

    async def promote(self, compose: Compose, img: cat.CityImage, item: dict) -> bool:
        current = await self.docker.image_inspect(img.tag)
        previous = img.tagged("previous")
        if current:
            await self.docker.image_tag(current["Id"], previous)
        await self.docker.image_tag(item["candidate"], img.tag)
        await self.docker.image_remove(item["candidate"])
        item["previous"] = current["Id"][:19] if current else None
        services = [s for s in img.services if s != cat.SELF]
        if cat.SELF in img.services:
            item["result"] = "ready_self"
        replaced = []
        for svc in services:
            self.log(f"{svc}: replacing")
            code, out = await compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", svc, timeout=300)
            replaced.append(svc)
            ok, why = (code == 0, out[-800:]) if code != 0 else await self.healthy(svc)
            if ok and svc == "web":
                ok, why = await self.web_smoke()
            if not ok:
                self.log(f"{svc}: {why}")
                await self.rollback_image(compose, img, replaced)
                item["result"], item["why"] = "rolled_back", f"{svc} failed after the rollout: {why}"
                await self.incident(f"Patch run #{self.run_id}: {svc} failed with the new {img.name}"
                                    f" ({why}); it is back on the previous image.",
                                    "Done automatically: the previous image is running again.")
                return False
            self.log(f"{svc}: healthy on the new image")
        if not services and cat.SELF not in img.services:
            self.log(f"{img.name}: no running service; the next jobs use the new image")
        if item["result"] != "ready_self":
            item["result"] = "rolled_out"
        return True

    async def healthy(self, service: str, timeout: float = HEALTH_TIMEOUT) -> tuple[bool, str]:
        deadline = time.monotonic() + timeout
        state = "no container"
        while time.monotonic() < deadline:
            containers = await self.docker.service_containers(PROJECT, service, all_=True)
            info = await self.docker.inspect(containers[0]["Id"]) if containers else None
            if info:
                st = info["State"]
                health = (st.get("Health") or {}).get("Status")
                state = f"{st.get('Status')}" + (f", {health}" if health else "") + \
                        (f", restarts {info.get('RestartCount')}" if info.get("RestartCount") else "")
                if st.get("Status") == "running" and health in ("healthy", None):
                    if health is None:
                        await asyncio.sleep(10)
                    return True, state
                if st.get("Status") in ("exited", "dead") or (info.get("RestartCount") or 0) >= 2 \
                        or health == "unhealthy":
                    return False, f"not healthy ({state})"
            await asyncio.sleep(3)
        return False, f"not healthy after {timeout:.0f} s ({state})"

    async def web_smoke(self) -> tuple[bool, str]:
        results = await asyncio.to_thread(smoke.checks, WEB)
        failed = [f"{n}: {d}" for n, ok, d in results if not ok]
        return (not failed), ("smoke tests: " + "; ".join(failed)) if failed else "smoke tests passed"

    async def rollback_image(self, compose: Compose, img: cat.CityImage, services: list[str]) -> bool:
        """True when the previous image is back, and healthy where a service runs it."""
        previous = img.tagged("previous")
        if not await self.docker.image_inspect(previous):
            self.log(f"{img.name}: no previous image to go back to")
            return False
        healthy = True
        await self.docker.image_tag(previous, img.tag)
        for svc in services:
            code, out = await compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", svc, timeout=300)
            ok, why = await self.healthy(svc)
            self.log(f"{svc}: back on the previous image ({'healthy' if ok else why})")
            healthy = healthy and ok
        return healthy

    async def cleanup(self) -> None:
        """Every build leaves old layers and build cache behind.  Drop untagged
        images (latest, previous and images of running containers stay), prune
        build cache to the configured cap, and remove :previous worker images
        older than PREVIOUS_MAX_AGE_DAYS when a newer :latest exists and passed
        its checks (service :previous tags are kept for rollback)."""
        cache_cap = f"{getattr(self.settings, 'docker_build_cache_gb', 4)}gb"
        prune_flag = await _buildx_prune_flag()
        for cmd in (["docker", "image", "prune", "-f"],
                    ["docker", "builder", "prune", "-af", prune_flag, cache_cap]):
            try:
                code, out = await run(cmd, timeout=900)
            except Exception as exc:  # noqa: BLE001 - a cleanup never fails the run
                code, out = 1, f"{type(exc).__name__}: {exc}"
            last = (out.strip().splitlines() or ["done"])[-1]
            self.log(f"{' '.join(cmd[1:3])}: {last if code == 0 else 'failed: ' + out[-300:]}")
        await diskclean.remove_candidates(self.docker, self.log)
        await self._prune_old_worker_previous()

    async def _prune_old_worker_previous(self) -> None:
        await diskclean.prune_previous(self.docker, self.log, PREVIOUS_MAX_AGE_DAYS)

    # ---------- disk space check ----------

    def _free_gb(self) -> float | None:
        """GB free on the city's data disk.  Returns None when the path is unavailable."""
        path = os.environ.get("CITY_DISK_PATH", "/srv/city/backups")
        try:
            st = os.statvfs(path)
            return st.f_bavail * st.f_frsize / 1e9
        except OSError:
            return None

    async def check_disk_before_build(self) -> None:
        """If free disk is below patch_min_free_gb, clean up first; if still below, raise PatchError."""
        min_gb = getattr(self.settings, "patch_min_free_gb", 10)
        free = self._free_gb()
        if free is None or free >= min_gb:
            # Disk is fine: clear any previous low-disk refusal.
            if self.records and hasattr(self.records, "state_delete"):
                try:
                    await self.records.state_delete(DISK_LOW_KEY)
                except Exception:  # noqa: BLE001
                    pass
            return
        self.log(f"disk: {free:.1f} GB free (minimum {min_gb} GB); cleaning up before building")
        await self.cleanup()
        free = self._free_gb()
        if free is not None and free < min_gb:
            msg = (f"not enough free disk space to build ({free:.1f} GB free, need {min_gb} GB): "
                   "free disk space and retry, or lower patch_min_free_gb in settings")
            if self.records and hasattr(self.records, "state_set"):
                await self.records.state_set(DISK_LOW_KEY, {"free_gb": round(free, 1), "min_gb": min_gb,
                                                             "run_id": self.run_id})
            raise PatchError(msg)
        if free is not None:
            # After cleanup, disk is fine: clear any stale refusal entry.
            if self.records and hasattr(self.records, "state_delete"):
                try:
                    await self.records.state_delete(DISK_LOW_KEY)
                except Exception:  # noqa: BLE001
                    pass
            self.log(f"disk: {free:.1f} GB free after cleanup, proceeding")

    # ---------- 7. the security service replaces itself ----------

    async def self_update(self, compose: Compose, item: dict, result: str) -> None:
        """A helper container from the previous (running, known-good) image runs the
        rollout of the security service, so the run survives its own container."""
        previous = "city-security:previous"
        SELF_UPDATE_FILE.unlink(missing_ok=True)
        spec = {
            "Image": previous, "Entrypoint": ["city-security"],
            "Cmd": ["self-update", "--project-dir", str(compose.dir), "--run", str(self.run_id)],
            "Env": [f"XDG_RUNTIME_DIR={os.environ.get('XDG_RUNTIME_DIR', '')}",
                    "DOCKER_HOST=unix:///var/run/docker.sock", "HOME=/tmp"],
            "Labels": {"city.managed": "true", "city.role": "self-update"},
            "HostConfig": {
                "AutoRemove": True, "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"], "Memory": 256 * 2**20, "NetworkMode": "none",
                "Tmpfs": {"/tmp": "mode=1777"},
                "Binds": [f"{os.environ.get('XDG_RUNTIME_DIR', '')}/docker.sock:/var/run/docker.sock",
                          f"{WORKDIR}:{WORKDIR}"],
            },
        }
        item["result"] = "self_update_started"
        self.log("security: a helper container replaces this service now (result in the next log lines)")
        await self.flush(result, force=True)
        cid = await self.docker.create(f"city-security-update-{self.run_id}", spec)
        await self.docker.start(cid)
        self.self_updating = True


class WebProbe:
    """Asks the website's health every second during a run: the record of downtime."""

    def __init__(self, url: str | None = None):
        self.url = (url or WEB).rstrip("/") + "/health"
        self.total = self.failed = 0
        self.longest = 0.0
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        down_since = None
        async with httpx.AsyncClient(timeout=3) as client:
            while True:
                ok = False
                try:
                    ok = (await client.get(self.url)).status_code == 200
                except httpx.HTTPError:
                    pass
                self.total += 1
                t = time.monotonic()
                if ok:
                    down_since = None
                else:
                    self.failed += 1
                    down_since = down_since or t
                    self.longest = max(self.longest, t - down_since + 1)
                await asyncio.sleep(1)


async def finish_self_update(records, log=print) -> None:
    """Run by the new security container at start: record the helper's result."""
    try:
        data = json.loads(SELF_UPDATE_FILE.read_text())
    except (OSError, ValueError):
        return
    SELF_UPDATE_FILE.unlink(missing_ok=True)
    run_id = data.get("run")
    run_row = await records.patch_run(int(run_id)) if str(run_id).isdigit() else None
    if run_row:
        items = run_row["images"]
        for item in items:
            if item.get("image") == "city-security":
                item["result"] = "rolled_out" if data.get("ok") else "rolled_back"
        text = run_row["log"] + "\n" + "\n".join(f"{now()} security: {line}" for line in data.get("log", []))
        await records.patch_update(int(run_id), items, text,
                                   run_row["result"] if data.get("ok") else "rolled_back")
        if not data.get("ok"):
            await _self_update_failed(records, str(run_id), log)
    log(f"self-update of run {run_id}: {'ok' if data.get('ok') else 'rolled back'}")


async def _self_update_failed(records, run_id: str, log) -> None:
    """The run had ended well before this service was replaced: say it now, and publish nothing."""
    from city.notify_push import push_all
    from city.security.selfdeploy import STATE_KEY

    report.request("incident", f"Patch run #{run_id}: the security service failed on its new image;"
                               " it is back on the previous one.", "Done automatically.")
    try:
        state = await records.state_get(STATE_KEY) or {}
        if state.get("run") == int(run_id):
            await records.state_set(STATE_KEY, {**state, "result": "rolled_back", "failed": state.get("deployed")})
        if (await records.state_get(LIVE_KEY) or {}).get("run") == int(run_id):
            await records.state_delete(LIVE_KEY)
        await push_all(records, "Security alert", "A patch run failed; see the Security page", "/city/security")
    except Exception as exc:  # noqa: BLE001 - never stops the service's start
        log(f"could not record the failed self-update: {type(exc).__name__}: {exc}")


async def self_update_helper(docker, project_dir: str, run_id: str) -> int:
    """In the helper container: replace the security service, roll it back if it
    does not turn healthy, and leave the result for the new container."""
    lines: list[str] = []
    compose = Compose(Path(project_dir))
    await asyncio.sleep(5)          # the old container records its task and its night first
    code, out = await compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", cat.SELF, timeout=300)
    lines.append(f"compose up: exit {code}")
    probe = PatchRun(docker, None, trigger="self-update")
    ok, why = (False, out[-300:]) if code != 0 else await probe.healthy(cat.SELF)
    lines.append(f"new security container: {why}")
    if not ok:
        await docker.image_tag("city-security:previous", "city-security:latest")
        code, out = await compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", cat.SELF, timeout=300)
        ok2, why2 = await probe.healthy(cat.SELF)
        lines.append(f"back on the previous image: {why2}")
    SELF_UPDATE_FILE.write_text(json.dumps({"run": run_id, "ok": ok, "log": lines}))
    return 0 if ok else 1
