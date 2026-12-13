"""0.9.13: automatic issue runs with PostgreSQL: the dispatcher checks GitHub through a short-lived container,
saves the owner's issues, and starts an issues run when no job review is due."""

import asyncio
import json

from city.config import Settings
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg, open_records
from .test_autonomy_pg import AutoDocker

pytestmark = needs_pg


def gh(number, updated="2026-12-10T08:00:00+00:00", title=None):
    return {"number": number, "title": title or f"Issue {number}", "body": "Do it", "author": "owner",
            "url": f"https://github.com/owner/repo/issues/{number}", "updated_at": updated,
            "state": "open", "owner_comments": []}


class IssueDocker(AutoDocker):
    """Also answers the issue check's container with the issues in self.github."""

    def __init__(self, fake_aider):
        super().__init__(fake_aider)
        self.github: list[dict] | str = []

    async def start(self, cid):
        spec = self.procs[cid]["spec"]
        if spec["Labels"]["city.role"] == "issues":
            out = self.github if isinstance(self.github, str) else \
                "CITY-RESULT " + json.dumps({"issues": self.github}) + "\n"
            self.procs[cid]["proc"] = await asyncio.create_subprocess_exec(
                "printf", "%s", out, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            return
        await super().start(cid)


def test_issues_are_saved_pending_and_handled(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            assert await records.issues_sync("owner/repo", [gh(1), gh(2)]) == 2
            assert [i["number"] for i in await records.issues_pending("owner/repo", 1)] == [1]
            assert await records.issues_updated_at("owner/repo") == {
                "1": "2026-12-10T08:00:00+00:00", "2": "2026-12-10T08:00:00+00:00"}
            await records.issues_handled("owner/repo", [gh(1), gh(2)], 7)
            assert await records.issues_pending("owner/repo", 10) == []
            # Edited: pending again. Gone from GitHub's open list: closed, never pending.
            assert await records.issues_sync("owner/repo", [gh(2, "2026-12-10T09:00:00+00:00", "Edited")]) == 1
            (two,) = await records.issues_pending("owner/repo", 10)
            assert two["title"] == "Edited" and two["handled_by"] == 7
            row = await records._one("SELECT state FROM github_issues WHERE number = 1")
            assert row["state"] == "closed"
            assert await records.issues_pending("other/repo", 10) == []
        finally:
            await pool.close()

    asyncio.run(body())


def test_closed_issue_with_new_owner_comment_is_pending(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            first = gh(22, "2026-12-10T08:00:00+00:00")
            await records.issues_sync("owner/repo", [first])
            await records.issues_handled("owner/repo", [first], 7)

            closed = {**first, "state": "closed", "updated_at": "2026-12-10T09:00:00+00:00"}
            closed["owner_comments"] = [{"created_at": "2026-12-10T08:30:00Z", "body": "older"}]
            assert await records.issues_sync("owner/repo", [closed]) == 0

            follow_up = {**closed, "updated_at": "2026-12-11T08:00:00+00:00"}
            follow_up["owner_comments"] = [
                {"created_at": "2026-12-10T08:30:00Z", "body": "older"},
                {"created_at": "2026-12-11T08:00:00Z", "body": "still terrible"},
            ]
            assert await records.issues_sync("owner/repo", [follow_up]) == 1
            (pending,) = await records.issues_pending("owner/repo", 10)
            assert pending["state"] == "closed" and pending["number"] == 22

            await records.issues_handled("owner/repo", [pending], 8)
            assert await records.issues_pending("owner/repo", 10) == []
        finally:
            await pool.close()

    asyncio.run(body())


def test_the_dispatcher_checks_github_and_starts_an_issues_run(pg_dsn, tmp_path):
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"),
                        issues_repo="owner/repo", issues_project="agentopolis", issues_per_run=2,
                        planner_reviews_per_day=10)

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = IssueDocker(tmp_path / "aider")
        d = Dispatcher(settings, records, docker)

        async def check():
            d._review_checked = 0.0
            await d.maybe_review()
            if d.review_task:
                await d.review_task

        async def gap():
            await records._exec("UPDATE planner_reviews SET started_at = now() - interval '1 hour'")

        try:
            # The check: a short-lived container from city-app on the egress network, no token, no mounts.
            docker.github = [{**gh(1), "owner_comments": [
                {"created_at": "2026-12-10T08:30:00Z", "body": "follow-up"}]}, gh(2), gh(3)]
            await d.maybe_check_issues()
            spec = next(s for s in docker.created if s["Labels"]["city.role"] == "issues")
            assert spec["Cmd"] == ["python", "-m", "city.issues", "owner/repo"]
            env = dict(e.split("=", 1) for e in spec["Env"])
            assert json.loads(env["CITY_ISSUE_UPDATED_ATS"]) == {}
            assert spec["HostConfig"]["NetworkMode"] == "city_egress" and not spec["HostConfig"].get("Binds")
            assert spec["HostConfig"]["ReadonlyRootfs"] and spec["HostConfig"]["CapDrop"] == ["ALL"]
            assert len(await records.issues_pending("owner/repo", 10)) == 3
            n = len(docker.created)
            await d.maybe_check_issues()
            assert len(docker.created) == n                              # once per issues_check_minutes

            # No such project yet: the issues wait.
            await check()
            assert await records.reviews_recent() == []
            pid = await records.project_create("agentopolis", "/srv/city/projects/agentopolis", None)
            await records.project_set_repo(pid, "ready", "main")

            # A run with at most issues_per_run issues, in the environment, the jobs to issues_project.
            await check()
            run = (await records.reviews_recent())[0]
            assert run["kind"] == "issues" and run["issues"] == [1, 2] and run["status"] == "done"
            spec = next(s for s in docker.created if s["Labels"]["city.role"] == "review")
            assert spec["Cmd"][:7] == ["issues", "--id", str(run["id"]), "--repo", "owner/repo",
                                       "--project", "agentopolis"]
            env = dict(e.split("=", 1) for e in spec["Env"])
            run_issues = json.loads(env["CITY_ISSUES_JSON"])
            assert [i["number"] for i in run_issues] == [1, 2]
            assert run_issues[0]["owner_comments"] == [
                {"created_at": "2026-12-10T08:30:00Z", "body": "follow-up"}]
            assert "docker.sock" not in json.dumps(spec) and "/srv/city/app" not in json.dumps(spec)
            assert [i["number"] for i in await records.issues_pending("owner/repo", 10)] == [3]

            # A run that does not finish leaves its issues pending.
            await gap()
            docker.answers["review"] = (0, 'CITY-RESULT {"status": "failed", "error": "boom"}\n', "")
            await check()
            assert (await records.reviews_recent())[0]["status"] == "failed"
            assert [i["number"] for i in await records.issues_pending("owner/repo", 10)] == [3]

            # Jobs in review come first; the issue waits for the next run.
            await gap()
            docker.answers["review"] = (0, 'CITY-RESULT {"status": "done", "summary": "ok", "turns": 1}\n', "")
            (a,) = await records.jobs_create(pid, [{"title": "#3 A", "goal": "g", "done_criteria": "d"}])
            await records._exec("UPDATE jobs SET status = 'in_review', updated_at = now() WHERE id = %s", (a,))
            await check()
            run = (await records.reviews_recent())[0]
            assert run["kind"] == "jobs" and run["jobs"] == [a]
            await records._exec("UPDATE jobs SET status = 'accepted' WHERE id = %s", (a,))     # what the run did
            await gap()
            await check()
            run = (await records.reviews_recent())[0]
            assert run["kind"] == "issues" and run["issues"] == [3]
            assert await records.issues_pending("owner/repo", 10) == []

            # A failed check is logged once and changes nothing.
            d._issues_checked = None
            docker.github = "CITY-ERROR GitHub answered 403 for owner/repo\n"
            await d.maybe_check_issues()
            assert "issues-fetch" in d._warned and await records.issues_pending("owner/repo", 10) == []
        finally:
            await pool.close()

    asyncio.run(body())
