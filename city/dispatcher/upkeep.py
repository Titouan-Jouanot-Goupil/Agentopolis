"""What keeps the city tidy between jobs: old jobs, workspaces, installs, previews and history
rows go, the daily ideas are filed, and each project's git credential is checked."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from city.dispatcher import cleanup as job_cleanup, deps
from city.dispatcher.ideas import idea_due, idea_job
from city.dispatcher.previews import remove_preview
from city.dispatcher.helpers import redact

log = logging.getLogger("city.dispatcher")
CREDENTIAL_CHECKS_KEY = "credential_checks"      # city_state: {project id: the last check of its credential}
CREDENTIAL_CHECK_HOUR = 3                        # UTC: the nightly check starts at this hour
DEPS_PRUNE_SECONDS = 3600
WATCHDOG_CLEANUP_KEY = "watchdog_cleanup_now"


class Upkeep:
    """Part of the Dispatcher (service.py), which holds the state these methods read."""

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
