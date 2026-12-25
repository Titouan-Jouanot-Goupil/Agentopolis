"""What the planner works from: pre-reviews and reviews, the owner's issues, members' chat."""

from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

from city.chatfiles import KEEP_DAYS, MAX_KEPT
from city.records.base import Base, JOB_COLUMNS, JOB_FROM


class PlanningRecords(Base):
    async def chat_list(self, admin_id: int, limit: int = 100) -> list[dict]:
        """The conversation's last messages, oldest first, each with its files (gone: past their 30 days)."""
        rows = await self._all(
            "SELECT m.*, j.status AS job_status, coalesce((SELECT jsonb_agg(jsonb_build_object('id', f.id, 'name', f.name,"
            " 'size', f.size, 'gone', f.data IS NULL) ORDER BY f.id) FROM chat_files f WHERE f.message_id = m.id), '[]')"
            " AS files FROM chat_messages m LEFT JOIN jobs j ON j.id = m.job_id"
            " WHERE m.admin_id = %s ORDER BY m.id DESC LIMIT %s", (admin_id, limit))
        return list(reversed(rows))

    async def chat_add(self, admin_id: int, author: str, body: str, job_id: int | None = None,
                       worker: str | None = None, files: list[tuple[str, bytes]] = ()) -> int:
        """The message and its files together. Past MAX_KEPT for this person, the oldest files' content goes."""
        async with self.pool.connection() as conn, conn.transaction():
            row = await (await conn.execute(
                "INSERT INTO chat_messages (admin_id, author, body, job_id, worker) VALUES (%s, %s, %s, %s, %s)"
                " RETURNING id", (admin_id, author, body, job_id, worker))).fetchone()
            for name, data in files:
                await conn.execute("INSERT INTO chat_files (message_id, name, size, data) VALUES (%s, %s, %s, %s)",
                                   (row["id"], name, len(data), data))
            if files:
                await conn.execute(
                    "UPDATE chat_files SET data = NULL WHERE id IN (SELECT id FROM (SELECT f.id, sum(f.size)"
                    " OVER (ORDER BY f.id DESC) AS total FROM chat_files f JOIN chat_messages m ON m.id = f.message_id"
                    " WHERE m.admin_id = %s AND f.data IS NOT NULL) kept WHERE total > %s)", (admin_id, MAX_KEPT))
        return row["id"]

    async def chat_files_until(self, admin_id: int, message_id: int, messages: int) -> list[dict]:
        """The files still there of this person's last messages, up to and with this one, newest first."""
        return await self._all(
            "SELECT f.id, f.name, f.size FROM chat_files f WHERE f.data IS NOT NULL AND f.message_id IN"
            " (SELECT id FROM chat_messages WHERE admin_id = %s AND id <= %s ORDER BY id DESC LIMIT %s) ORDER BY f.id DESC",
            (admin_id, message_id, messages))

    async def chat_file(self, admin_id: int, file_id: int) -> dict | None:
        """One file, for the person whose conversation holds it and for nobody else."""
        return await self._one(
            "SELECT f.name, f.data FROM chat_files f JOIN chat_messages m ON m.id = f.message_id"
            " WHERE f.id = %s AND m.admin_id = %s AND f.data IS NOT NULL", (file_id, admin_id))

    async def chat_answer(self, job_id: int) -> dict | None:
        """The answer message of a chat job (from a worker or the city), or None."""
        return await self._one("SELECT * FROM chat_messages WHERE job_id = %s AND author <> 'you' ORDER BY id LIMIT 1",
                               (job_id,))

    async def chat_set_job(self, message_id: int, job_id: int) -> None:
        await self._exec("UPDATE chat_messages SET job_id = %s WHERE id = %s", (job_id, message_id))

    async def chat_choices(self, admin_id: int) -> tuple[set[str], set[str]]:
        """The workers left out of this person's questions: (by the admins, by the person)."""
        row = await self._one("SELECT chat_off, chat_skip FROM admins WHERE id = %s", (admin_id,))
        return (set(row["chat_off"]), set(row["chat_skip"])) if row else (set(), set())

    async def chat_refuse(self, admin_id: int, slugs: set[str]) -> bool:
        """The admins' list for a member (never for an admin); questions already waiting follow it at once."""
        return await self._chat_left_out("chat_off = %s WHERE id = %s AND role = 'member'", admin_id, slugs)

    async def chat_skip(self, admin_id: int, slugs: set[str]) -> bool:
        """The person's own list. It can only leave out more workers than the admins do."""
        return await self._chat_left_out("chat_skip = %s WHERE id = %s", admin_id, slugs)

    async def _chat_left_out(self, change: str, admin_id: int, slugs: set[str]) -> bool:
        done = await self._exec(f"UPDATE admins SET {change}", (sorted(slugs), admin_id)) == 1
        if done:
            await self.notify("job")
        return done

    async def chat_open_count(self, admin_id: int) -> int:
        """Questions of this person still waiting for an answer."""
        row = await self._one(
            "SELECT count(*) AS n FROM chat_messages m WHERE m.admin_id = %s AND m.author = 'you' AND m.job_id IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM chat_messages a WHERE a.job_id = m.job_id AND a.author <> 'you')",
            (admin_id,))
        return int(row["n"]) if row else 0

    async def chat_jobs_finished(self) -> list[dict]:
        """Chat jobs that ended (in review, failed or cancelled) and have no answer message yet."""
        return await self._all(
            f"SELECT {JOB_COLUMNS}, m.admin_id AS asker {JOB_FROM} JOIN chat_messages m ON m.job_id = j.id AND m.author = 'you'"
            " WHERE j.kind = 'chat' AND j.status IN ('in_review', 'failed', 'cancelled')"
            " AND NOT EXISTS (SELECT 1 FROM chat_messages a WHERE a.job_id = j.id AND a.author <> 'you')"
            " ORDER BY j.id LIMIT 20")

    async def review_start(self, jobs: list[int], kind: str = "jobs", issues: list[int] | None = None) -> int:
        row = await self._one("INSERT INTO planner_reviews (jobs, kind, issues) VALUES (%s, %s, %s) RETURNING id",
                              (jobs, kind, issues or []))
        return row["id"]

    async def review_finish(self, review_id: int, status: str, summary: str = "", error: str | None = None,
                            turns: int | None = None, sleep_until: datetime | None = None) -> None:
        await self._exec(
            "UPDATE planner_reviews SET status = %s, summary = %s, error = %s, turns = %s, sleep_until = %s,"
            " finished_at = now() WHERE id = %s",
            (status, summary[:20_000], (error or None) and error[:2000], turns, sleep_until, review_id))

    async def reviews_recent(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM planner_reviews ORDER BY id DESC LIMIT %s", (limit,))

    async def review_last(self, statuses: tuple[str, ...] = ("running", "done", "failed", "limit")) -> dict | None:
        """The last run that counts (a 'busy' skip is not a run)."""
        return await self._one("SELECT * FROM planner_reviews WHERE status = ANY(%s) ORDER BY id DESC LIMIT 1",
                               (list(statuses),))

    async def review_get(self, review_id: int) -> dict | None:
        return await self._one("SELECT * FROM planner_reviews WHERE id = %s", (review_id,))

    async def reviews_ended(self, limit: int = 20) -> list[dict]:
        """The last ended runs that review jobs, newest first (issue and audit runs do not count)."""
        return await self._all("SELECT id, status, started_at FROM planner_reviews WHERE kind = 'jobs'"
                               " AND status IN ('done', 'failed') ORDER BY id DESC LIMIT %s", (limit,))

    async def reviews_since(self, since: datetime) -> int:
        row = await self._one(
            "SELECT count(*) AS n FROM planner_reviews WHERE started_at >= %s AND status IN ('running', 'done', 'failed')",
            (since,))
        return int(row["n"])

    async def reviews_interrupted(self) -> list[dict]:
        """Close the runs a restart cut off; returns them (id, kind)."""
        return await self._all(
            "UPDATE planner_reviews SET status = 'failed', error = 'interrupted by a dispatcher restart',"
            " finished_at = now() WHERE status = 'running' RETURNING id, kind")

    async def reviews_prune(self, keep: int = 500) -> int:
        return await self._exec(
            "DELETE FROM planner_reviews WHERE id < (SELECT min(id) FROM"
            " (SELECT id FROM planner_reviews ORDER BY id DESC LIMIT %s) t)", (keep,))

    async def history_prune(self) -> dict[str, int]:
        """Old rows of tables that only ever grew. The newest row of each kind always stays: pages
        and schedules read it. Quota events stay a year (the Usage page works out limits from them)."""
        out = {}
        for table, days, keep in (
                ("test_runs", 60, "SELECT max(id) FROM test_runs GROUP BY kind, result"),
                ("scans", 90, "SELECT max(id) FROM scans GROUP BY result"),
                ("patch_runs", 180, "SELECT max(id) FROM patch_runs GROUP BY result"),
                ("security_tasks", 90, "SELECT max(id) FROM security_tasks GROUP BY kind, status"),
                ("worker_tasks", 90, "SELECT max(id) FROM worker_tasks GROUP BY worker_id, kind, status"),
                ("git_tasks", 90, "SELECT max(id) FROM git_tasks GROUP BY project_id, kind, status")):
            out[table] = await self._exec(
                f"DELETE FROM {table} WHERE finished_at < now() - make_interval(days => %s) AND id NOT IN ({keep})",
                (days,))
        out["chat_files"] = await self._exec(
            "UPDATE chat_files SET data = NULL WHERE data IS NOT NULL AND created_at < now() - make_interval(days => %s)",
            (KEEP_DAYS,))
        out["login_attempts"] = await self._exec("DELETE FROM login_attempts WHERE at < now() - interval '90 days'")
        out["events"] = await self._exec(
            "DELETE FROM events WHERE (job_id IS NULL AND kind <> 'quota_hit' AND at < now() - interval '90 days')"
            " OR at < now() - interval '365 days'")
        out["vulns"] = await self._exec(
            "DELETE FROM vulns WHERE status = 'patched' AND patched_at < now() - interval '90 days'")
        return out

    async def issues_updated_at(self, repo: str) -> dict[str, str]:
        """Timestamps passed to the fetcher so it only requests comments for changed issues."""
        rows = await self._all("SELECT number, updated_at FROM github_issues WHERE repo = %s", (repo,))
        return {str(row["number"]): row["updated_at"].isoformat() for row in rows}

    async def issues_sync(self, repo: str, issues: list[dict]) -> int:
        """Save issues GitHub gave; open issues missing from the list are closed. Returns how many are pending."""
        numbers = [int(i["number"]) for i in issues]
        async with self.pool.connection() as conn, conn.transaction():
            for i in issues:
                await conn.execute(
                    "INSERT INTO github_issues"
                    " (repo, number, title, body, author, url, updated_at, state, owner_comments)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, '[]'::jsonb))"
                    " ON CONFLICT (repo, number) DO UPDATE SET"
                    " title = EXCLUDED.title, body = EXCLUDED.body, author = EXCLUDED.author, url = EXCLUDED.url,"
                    " owner_comments = CASE WHEN github_issues.updated_at IS DISTINCT FROM EXCLUDED.updated_at"
                    " THEN COALESCE(EXCLUDED.owner_comments, '[]'::jsonb) ELSE github_issues.owner_comments END,"
                    " handled_updated_at = CASE WHEN github_issues.state = 'open' AND EXCLUDED.state = 'closed'"
                    " THEN EXCLUDED.updated_at ELSE github_issues.handled_updated_at END,"
                    " updated_at = EXCLUDED.updated_at, state = EXCLUDED.state, seen_at = now()",
                    (repo, int(i["number"]), i["title"], i["body"], i["author"], i["url"], i["updated_at"],
                     i.get("state", "open"),
                     Jsonb(i["owner_comments"]) if i.get("owner_comments") is not None else None))
            await conn.execute("UPDATE github_issues SET state = 'closed' WHERE repo = %s AND state = 'open'"
                               " AND NOT (number = ANY(%s))", (repo, numbers))
        return len(await self.issues_pending(repo, 1000))

    async def issues_pending(self, repo: str, limit: int) -> list[dict]:
        """Open issues not handled since an edit, and closed issues with a newer owner comment."""
        return await self._all(
            "SELECT i.* FROM github_issues i WHERE i.repo = %s AND ("
            " (i.state = 'open' AND (i.handled_updated_at IS NULL OR i.handled_updated_at < i.updated_at))"
            " OR (i.state = 'closed' AND EXISTS (SELECT 1 FROM"
            "     jsonb_array_elements(i.owner_comments) AS owner_comment(value)"
            "     WHERE (owner_comment.value->>'created_at')::timestamptz >"
            "           COALESCE(i.handled_updated_at, '-infinity'::timestamptz)))"
            " ) ORDER BY i.number LIMIT %s",
            (repo, limit))

    async def issues_handled(self, repo: str, taken: list[dict], review_id: int) -> None:
        """A run that finished took these issues as they were when it started."""
        for i in taken:
            await self._exec("UPDATE github_issues SET handled_updated_at = %s, handled_by = %s"
                             " WHERE repo = %s AND number = %s", (i["updated_at"], review_id, repo, i["number"]))

    async def project_preview_set(self, project_id: int, install_cmd: str, build_cmd: str, output_dir: str) -> None:
        await self._exec(
            "UPDATE projects SET install_cmd = %s, build_cmd = %s, output_dir = %s, updated_at = now() WHERE id = %s",
            (install_cmd, build_cmd, output_dir, project_id))

    async def claims_pause(self, reason: str, by: str) -> None:
        """No job starts while this row exists; running jobs hand off (pause_reason patching)."""
        await self.state_set("claims_paused", {"reason": reason[:200], "by": by[:100]})
        await self.notify("claims")

    async def claims_resume(self) -> bool:
        done = await self.state_delete("claims_paused")
        if done:
            await self.notify("claims")
        return done

    async def claims_paused(self) -> dict | None:
        return await self.state_get("claims_paused")
