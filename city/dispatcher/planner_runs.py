"""The planner's runs the dispatcher starts by itself: reviews of finished jobs (with the workers'
pre-reviews), issue runs, audit days, and the release pull request of the city (self-publish)."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from datetime import UTC, datetime, timedelta

from city import audits, chat
from city.dispatcher.docker import Mount, RunSpec
from city.dispatcher.quota import parse_utc
from city.dispatcher.helpers import parse_task_output

log = logging.getLogger("city.dispatcher")
REVIEW_CHECK_SECONDS = 60                       # how often the dispatcher looks for jobs to review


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


class PlannerRuns:
    """Part of the Dispatcher (service.py), which holds the state these methods read."""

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
        await self.deliver_answers()

    async def deliver_answers(self) -> None:
        """The finished questions' answers go to the Chat page: at the end of each question's run, and
        once a minute for what that missed. One at a time, or an answer could be sent twice."""
        try:
            async with self.answers_lock:
                await chat.step(self.records, log, self.projects_root)
        except Exception:                        # noqa: BLE001 - never stops the dispatcher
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
