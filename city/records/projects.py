"""Projects and the git tasks asked for on them."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from city.records.base import Base


class ProjectRecords(Base):
    async def project_create(self, name: str, path: str, repo_url: str | None,
                             status: str = "paused", requested_by: str | None = None,
                             credential: str | None = None) -> int | None:
        """status 'awaiting_approval' is a clone the planner asked for: no git work
        happens until an admin approves it on the Projects page."""
        row = await self._one(
            "INSERT INTO projects (name, path, repo_url, status, requested_by, credential)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (name) DO NOTHING RETURNING id",
            (name, path, repo_url, status, requested_by, credential),
        )
        return row["id"] if row else None

    async def project_set_credential(self, project_id: int, credential: str | None) -> None:
        await self._exec("UPDATE projects SET credential = %s, updated_at = now() WHERE id = %s",
                         (credential, project_id))

    async def project_set_pull_requests(self, project_id: int, allowed: bool) -> None:
        await self._exec("UPDATE projects SET allow_pull_requests = %s, updated_at = now() WHERE id = %s",
                         (allowed, project_id))

    async def project_set_ideas(self, project_id: int, enabled: bool, time: str, focus: str,
                                topics: list[str], ideas_per_day: int) -> None:
        await self._exec(
            "UPDATE projects SET ideas_enabled = %s, ideas_time = %s, ideas_focus = %s, ideas_topics = %s,"
            " ideas_per_day = %s, updated_at = now() WHERE id = %s",
            (enabled, time, focus, topics, ideas_per_day, project_id))

    async def credential_users(self) -> dict[str, list[str]]:
        """{credential name: [project names]}"""
        rows = await self._all("SELECT name, credential FROM projects WHERE credential IS NOT NULL ORDER BY name")
        out: dict[str, list[str]] = {}
        for r in rows:
            out.setdefault(r["credential"], []).append(r["name"])
        return out

    async def project_approve(self, project_id: int) -> bool:
        """An admin approves the planner's clone request: the clone starts, the project stays paused."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE projects SET status = 'paused', updated_at = now()"
                " WHERE id = %s AND status = 'awaiting_approval' RETURNING repo_url", (project_id,))
            row = await cur.fetchone()
            if not row:
                return False
            kind, args = ("clone", {}) if row["repo_url"] else ("init", {"branch": "main"})
            await conn.execute("INSERT INTO git_tasks (kind, project_id, args) VALUES (%s, %s, %s)",
                               (kind, project_id, Jsonb(args)))
        await self.notify("task")
        return True

    async def project_get(self, project_id: int) -> dict | None:
        return await self._one("SELECT * FROM projects WHERE id = %s", (project_id,))

    async def project_by_name(self, name: str) -> dict | None:
        return await self._one("SELECT * FROM projects WHERE name = %s", (name,))

    async def project_list(self, include_archived: bool = True) -> list[dict]:
        return await self._all(
            "SELECT p.*,"
            " count(j.id) AS jobs_total,"
            " count(j.id) FILTER (WHERE j.status IN ('ready', 'retry')) AS jobs_ready,"
            " count(j.id) FILTER (WHERE j.status = 'claimed') AS jobs_running,"
            " count(j.id) FILTER (WHERE j.status = 'in_review') AS jobs_in_review,"
            " count(j.id) FILTER (WHERE j.status = 'accepted') AS jobs_accepted"
            " FROM projects p LEFT JOIN jobs j ON j.project_id = p.id"
            " WHERE %s OR p.status <> 'archived'"
            " GROUP BY p.id ORDER BY p.status = 'archived', p.name",
            (include_archived,),
        )

    async def project_set_status(self, project_id: int, status: str) -> bool:
        n = await self._exec(
            "UPDATE projects SET status = %s, updated_at = now() WHERE id = %s", (status, project_id)
        )
        if n:
            await self.notify("project")
        return n == 1

    async def project_set_repo(self, project_id: int, repo_state: str, default_branch: str | None = None) -> None:
        await self._exec(
            "UPDATE projects SET repo_state = %s, default_branch = COALESCE(%s, default_branch),"
            " updated_at = now() WHERE id = %s",
            (repo_state, default_branch, project_id),
        )

    async def project_delete(self, project_id: int) -> bool:
        return await self._exec("DELETE FROM projects WHERE id = %s", (project_id,)) == 1

    async def task_create(self, kind: str, args: dict, project_id: int | None = None) -> int:
        row = await self._one(
            "INSERT INTO git_tasks (kind, args, project_id) VALUES (%s, %s, %s) RETURNING id",
            (kind, Jsonb(args), project_id),
        )
        await self.notify("task")
        return row["id"]

    async def task_get(self, task_id: int) -> dict | None:
        return await self._one("SELECT * FROM git_tasks WHERE id = %s", (task_id,))

    async def task_latest(self, project_id: int) -> dict | None:
        return await self._one(
            "SELECT * FROM git_tasks WHERE project_id = %s AND kind IN ('clone', 'init') ORDER BY id DESC LIMIT 1",
            (project_id,)
        )

    async def tasks_recent(self, project_id: int, kind: str, limit: int = 10) -> list[dict]:
        return await self._all(
            "SELECT * FROM git_tasks WHERE project_id = %s AND kind = %s ORDER BY id DESC LIMIT %s",
            (project_id, kind, limit))

    async def task_open(self, project_id: int, kind: str) -> dict | None:
        """A task of this kind still waiting or running for the project."""
        return await self._one(
            "SELECT * FROM git_tasks WHERE project_id = %s AND kind = %s AND status IN ('pending', 'running')"
            " ORDER BY id LIMIT 1", (project_id, kind))

    async def task_claim(self) -> dict | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE git_tasks SET status = 'running' WHERE id = ("
                " SELECT id FROM git_tasks WHERE status = 'pending' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)"
                " RETURNING *"
            )
            return await cur.fetchone()

    async def task_output(self, task_id: int, output: str) -> None:
        await self._exec("UPDATE git_tasks SET output = %s WHERE id = %s", (output, task_id))

    async def task_finish(self, task_id: int, ok: bool, output: str, result: dict | None, error: str | None) -> None:
        await self._exec(
            "UPDATE git_tasks SET status = %s, output = %s, result = %s, error = %s, finished_at = now()"
            " WHERE id = %s",
            ("done" if ok else "failed", output, Jsonb(result) if result is not None else None, error, task_id),
        )

    async def tasks_interrupted(self) -> int:
        """At dispatcher start: tasks left running by a crash or a reboot fail, and a
        project whose clone was interrupted can be cloned again."""
        n = await self._exec(
            "UPDATE git_tasks SET status = 'failed', error = 'interrupted by a dispatcher restart',"
            " finished_at = now() WHERE status = 'running'"
        )
        await self._exec(
            "UPDATE projects SET repo_state = 'failed', updated_at = now() WHERE repo_state = 'pending'"
            " AND NOT EXISTS (SELECT 1 FROM git_tasks t WHERE t.project_id = projects.id AND t.status = 'pending')"
        )
        return n
