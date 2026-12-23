"""Projects, jobs, workers, events and git tasks in PostgreSQL.

Shared by the website and the dispatcher. Rows come back as dicts.
A change the dispatcher must act on sends NOTIFY city_dispatch.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

CHANNEL = "city_dispatch"
LEASE_MINUTES = 10

JOB_COLUMNS = """
    j.id, j.project_id, j.parent_id, j.title, j.goal, j.context, j.done_criteria, j.depends_on,
    j.capability, j.priority, j.kind, j.status, j.pause_reason, j.worker_id, j.container_id,
    j.lease_expires_at, j.attempts, j.handoff_count, j.interruptions, j.token_budget, j.branch, j.base_commit,
    j.workdir, j.report, j.log_tail, j.last_error, j.planner_feedback, j.started_at, j.finished_at,
    j.created_at, j.updated_at, j.questions, j.pre_review, p.name AS project_name, p.path AS project_path, w.name AS worker_name,
    w.slug AS worker_slug,
    w.cost_class AS worker_cost, b.status AS build_status, b.head AS build_head, b.error AS build_error,
    b.requested_by AS build_requested_by
"""
# b: the job's preview build, which is also its build check (0.9.6).
JOB_FROM = ("FROM jobs j JOIN projects p ON p.id = j.project_id LEFT JOIN workers w ON w.id = j.worker_id"
            " LEFT JOIN previews b ON b.job_id = j.id")
# A job with questions (for you, the admin) waits for your answers instead of a worker.
INSERT_JOB = (
    "INSERT INTO jobs (project_id, parent_id, title, goal, context, done_criteria, capability,"
    " depends_on, priority, token_budget, questions, status, kind)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id"
)
LIVE_KEEP_DAYS = 7


def job_values(project_id: int, parent_id: int | None, job: dict, deps: list[int]) -> tuple:
    questions = job.get("questions") or None
    return (project_id, parent_id, job["title"], job["goal"], job.get("context", ""), job.get("done_criteria", ""),
            job.get("capability", "code"), deps, job.get("priority", 0), job.get("token_budget"),
            Jsonb(questions) if questions else None, "waiting_input" if questions else "ready", job.get("kind", "work"))


class Records:
    def __init__(self, pool: AsyncConnectionPool):
        self.pool = pool

    async def _one(self, sql: str, params: Any = None) -> dict | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            return await cur.fetchone()

    async def _all(self, sql: str, params: Any = None) -> list[dict]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            return await cur.fetchall()

    async def _exec(self, sql: str, params: Any = None) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)
            return cur.rowcount

    async def usage_jobs(self, since: datetime) -> list[dict]:
        return await self._all(
            "SELECT w.name AS worker, (COALESCE(j.finished_at, j.updated_at) AT TIME ZONE 'UTC')::date AS day,"
            " j.report->>'tokens_used' AS tokens_used FROM jobs j LEFT JOIN workers w ON w.id = j.worker_id"
            " WHERE COALESCE(j.finished_at, j.updated_at) >= %s ORDER BY day, worker", (since,))

    async def worker_token_sums(self, worker_id: int, since_30d: datetime,
                                since_7d: datetime, since_24h: datetime,
                                since_reset: datetime | None) -> dict:
        """Token totals for a single worker over four windows.
        since_reset is the last_quota_reset_at (or None for all time).
        Each total counts only jobs whose report includes tokens_used."""
        rows = await self._all(
            "SELECT j.report->>'tokens_used' AS tokens_used,"
            " COALESCE(j.finished_at, j.updated_at) AS at"
            " FROM jobs j"
            " WHERE j.worker_id = %s"
            " AND COALESCE(j.finished_at, j.updated_at) >= %s"
            " AND j.report->>'tokens_used' IS NOT NULL",
            (worker_id, since_30d))
        totals = {"tokens_24h": 0, "tokens_7d": 0, "tokens_30d": 0, "tokens_since_reset": 0}
        for row in rows:
            tokens = int(row["tokens_used"])
            at = row["at"]
            totals["tokens_30d"] += tokens
            if at >= since_7d:
                totals["tokens_7d"] += tokens
            if at >= since_24h:
                totals["tokens_24h"] += tokens
            if since_reset is None or at >= since_reset:
                totals["tokens_since_reset"] += tokens
        return totals

    async def usage_window_jobs(self, worker_id: int, since: datetime, exclude_job_id: int | None = None) -> list[dict]:
        return await self._all(
            "SELECT j.id, j.started_at, j.report->>'tokens_used' AS tokens_used FROM jobs j"
            " WHERE j.worker_id = %s AND j.started_at >= %s AND (%s::bigint IS NULL OR j.id <> %s)"
            " ORDER BY j.started_at", (worker_id, since, exclude_job_id, exclude_job_id))

    async def quota_hits_history(self, worker_id: int) -> list[dict]:
        return await self._all(
            "SELECT id, job_id, worker_id, at FROM events"
            " WHERE kind = 'quota_hit' AND worker_id = %s ORDER BY at, id", (worker_id,))

    async def usage_planner(self, since: datetime) -> list[dict]:
        return await self._all(
            "SELECT (started_at AT TIME ZONE 'UTC')::date AS day, count(*) AS runs,"
            " COALESCE(sum(EXTRACT(EPOCH FROM (COALESCE(finished_at, now()) - started_at)) / 60), 0) AS minutes"
            " FROM planner_reviews WHERE started_at >= %s GROUP BY day ORDER BY day", (since,))

    async def notify(self, what: str = "") -> None:
        await self._exec("SELECT pg_notify(%s, %s)", (CHANNEL, what))

    async def settings_overrides(self) -> list[dict]:
        return await self._all("SELECT key, value, updated_at FROM settings_overrides ORDER BY key")

    async def settings_override_set(self, key: str, value: Any) -> None:
        await self._exec(
            "INSERT INTO settings_overrides (key, value, updated_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (key, Jsonb(value)),
        )

    async def settings_override_delete(self, key: str) -> None:
        await self._exec("DELETE FROM settings_overrides WHERE key = %s", (key,))

    # ---------- projects ----------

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

    # ---------- git tasks ----------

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

    # ---------- jobs ----------

    async def job_create(self, project_id: int, title: str, goal: str, context: str = "", done_criteria: str = "",
                         capability: str = "code", depends_on: list[int] | None = None, priority: int = 0,
                         kind: str = "work", pre_review: dict | None = None) -> int:
        """pre_review: what a worker must find on the job from the moment it can be claimed
        (a chat job's canary)."""
        row = await self._one(
            "INSERT INTO jobs (project_id, title, goal, context, done_criteria, capability, depends_on, priority, kind,"
            " pre_review) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (project_id, title, goal, context, done_criteria, capability, depends_on or [], priority, kind,
             Jsonb(pre_review) if pre_review is not None else None),
        )
        await self.event(row["id"], None, "created", {})
        await self.notify("job")
        return row["id"]

    async def idea_context(self, project_id: int, topic: str | None = None) -> tuple[list[str], list[str]]:
        """Titles used to avoid repeating the project's recent and still-open work."""
        previous = await self._all(
            "SELECT title FROM jobs WHERE project_id = %s AND kind = 'idea' ORDER BY created_at DESC LIMIT 30",
            (project_id,),
        )
        if topic is not None:
            same_topic = await self._all(
                "SELECT title FROM jobs WHERE project_id = %s AND kind = 'idea' "
                "AND strpos(goal, %s) > 0 ORDER BY created_at DESC",
                (project_id, f"on this topic: {topic}."),
            )
            previous = list({row["title"]: row for row in [*previous, *same_topic]}.values())
        opened = await self._all(
            "SELECT title FROM jobs WHERE project_id = %s AND status IN ('ready', 'retry', 'claimed', 'in_review', 'waiting_input')"
            " ORDER BY created_at DESC",
            (project_id,),
        )
        return [r["title"] for r in previous], [r["title"] for r in opened]

    async def idea_count_today(self, project_id: int, day_start: datetime, day_end: datetime) -> int:
        row = await self._one(
            "SELECT count(*) AS count FROM jobs WHERE project_id = %s AND kind = 'idea' AND created_at >= %s AND created_at < %s",
            (project_id, day_start, day_end),
        )
        return row["count"]

    async def idea_create_once(self, project_id: int, jobs: list[dict], day_start: datetime, day_end: datetime,
                               rotate_topics: bool = False) -> int | None:
        """Create one daily idea under the per-project count and topic-rotation lock."""
        if not jobs:
            raise ValueError("at least one idea job is required")
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (project_id,))
            cur = await conn.execute(
                "SELECT ideas_next_topic, ideas_per_day FROM projects WHERE id = %s FOR UPDATE",
                (project_id,),
            )
            project = await cur.fetchone()
            if project is None:
                return None
            cur = await conn.execute(
                "SELECT count(*) AS count FROM jobs WHERE project_id = %s AND kind = 'idea' "
                "AND created_at >= %s AND created_at < %s",
                (project_id, day_start, day_end),
            )
            if (await cur.fetchone())["count"] >= project["ideas_per_day"]:
                return None
            job_index = project["ideas_next_topic"] % len(jobs) if rotate_topics else 0
            job = jobs[job_index]
            cur = await conn.execute(
                "INSERT INTO jobs (project_id, title, goal, context, done_criteria, capability, depends_on, kind)"
                " VALUES (%s, %s, %s, %s, %s, %s, '{}', 'idea') RETURNING id",
                (project_id, job["title"], job["goal"], job["context"], job["done_criteria"],
                 job.get("capability") or "research"),
            )
            job_id = (await cur.fetchone())["id"]
            await conn.execute("INSERT INTO events (job_id, kind, payload) VALUES (%s, 'created', '{}'::jsonb)", (job_id,))
            if rotate_topics:
                await conn.execute(
                    "UPDATE projects SET ideas_next_topic = %s, updated_at = now() WHERE id = %s",
                    ((job_index + 1) % len(jobs), project_id),
                )
        await self.notify("job")
        return job_id

    async def job_get(self, job_id: int) -> dict | None:
        return await self._one(f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.id = %s", (job_id,))

    async def job_delete(self, job_id: int) -> bool:
        return await self._exec("DELETE FROM jobs WHERE id = %s", (job_id,)) == 1

    async def ideas_to_decide(self, limit: int = 200) -> list[dict]:
        """Ideas a worker has written, waiting for the admin: Turn into a job or Dismiss."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.kind = 'idea' AND j.status = 'in_review'"
            " ORDER BY j.id DESC LIMIT %(n)s", {"n": limit})

    async def ideas_open_count(self) -> int:
        """Ideas not finished yet, all projects: waiting to run, running or in review."""
        row = await self._one("SELECT count(*) AS n FROM jobs WHERE kind = 'idea'"
                              " AND status NOT IN ('accepted', 'cancelled', 'failed', 'split')")
        return int((row or {}).get("n") or 0)

    async def ideas_to_decide_count(self) -> int:
        row = await self._one("SELECT count(*) AS n FROM jobs WHERE kind = 'idea' AND status = 'in_review'")
        return int((row or {}).get("n") or 0)

    async def job_list(self, project_id: int | None = None, status: str | None = None, limit: int = 200,
                       q: str | None = None) -> list[dict]:
        """Jobs, newest first. q: case-insensitive match on the title (% and _ are literal),
        or the exact id when q is a number."""
        q = (q or "").strip()
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" if q else None
        job_id = int(q) if q.isdigit() and len(q) < 18 else None
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM}"
            " WHERE (%(p)s::bigint IS NULL OR j.project_id = %(p)s) AND (%(s)s::text IS NULL OR j.status = %(s)s)"
            " AND (%(like)s::text IS NULL OR j.title ILIKE %(like)s OR j.id = %(jid)s::bigint)"
            " ORDER BY j.id DESC LIMIT %(n)s",
            {"p": project_id, "s": status, "n": limit, "like": like, "jid": job_id},
        )

    async def jobs_open(self) -> list[dict]:
        """The jobs the Metro map draws: open ones, and those accepted in the last 24 hours."""
        return await self._all(
            "SELECT id, title, status, project_id, updated_at FROM jobs"
            " WHERE kind NOT IN ('review', 'chat') AND (status IN ('ready', 'retry', 'claimed', 'in_review')"
            "   OR (status = 'accepted' AND updated_at > now() - interval '24 hours')) ORDER BY id")

    async def jobs_running_brief(self) -> list[dict]:
        """The running jobs as the City map shows them: the end of their log, not all of it."""
        return await self._all("SELECT id, title, project_id, right(log_tail, 2000) AS log_tail FROM jobs"
                               " WHERE status = 'claimed' ORDER BY id DESC LIMIT 100")

    async def jobs_questions_brief(self) -> list[dict]:
        return await self._all("SELECT j.id, j.title, j.questions, p.name AS project_name FROM jobs j"
                               " JOIN projects p ON p.id = j.project_id WHERE j.status = 'waiting_input'"
                               " ORDER BY j.id DESC LIMIT 50")

    async def project_busy(self, project_id: int) -> bool:
        row = await self._one("SELECT EXISTS (SELECT 1 FROM jobs WHERE project_id = %s AND status = 'claimed') AS busy",
                              (project_id,))
        return bool(row and row["busy"])

    async def job_counts(self) -> dict[str, int]:
        rows = await self._all("SELECT status, count(*) AS n FROM jobs GROUP BY status")
        return {r["status"]: r["n"] for r in rows}

    async def job_claim(self, worker_id: int, capabilities: list[str], lease_minutes: int = LEASE_MINUTES,
                        kinds: list[str] | None = None, busy: list[int] | None = None) -> dict | None:
        """Claim the next ready job for this worker: highest priority, then oldest; its
        project active; its dependencies all accepted. SKIP LOCKED, so two claims at
        the same moment never get the same job. A job paused by a quota, a killed
        container or a restart keeps its attempt number, and comes back with
        resumed_from set to that reason. busy: jobs whose previous run has not ended yet
        (cancelled, then tried again within seconds): never two containers in one workspace."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "WITH next AS ("
                "  SELECT j.id, j.pause_reason AS was_paused FROM jobs j JOIN projects p ON p.id = j.project_id"
                "  WHERE j.status IN ('ready', 'retry') AND p.status = 'active' AND p.repo_state = 'ready'"
                "    AND j.capability = ANY(%(caps)s) AND NOT (j.id = ANY(%(busy)s::bigint[]))"
                "    AND (%(kinds)s::text[] IS NULL OR (j.kind = ANY(%(kinds)s::text[])"
                "         AND coalesce(j.pre_review->>'drill', '') <> 'true'))"   # never the weekly chat drill
                "    AND NOT EXISTS (SELECT 1 FROM unnest(j.depends_on) AS d(id)"
                "                    LEFT JOIN jobs dj ON dj.id = d.id WHERE dj.status IS DISTINCT FROM 'accepted')"
                "  ORDER BY j.priority DESC, j.id LIMIT 1"
                "  FOR UPDATE OF j SKIP LOCKED)"
                " UPDATE jobs SET status = 'claimed', worker_id = %(w)s, container_id = NULL,"
                "   lease_expires_at = now() + make_interval(mins => %(lease)s),"
                "   attempts = attempts + CASE WHEN pause_reason IS NULL THEN 1 ELSE 0 END,"
                "   pause_reason = NULL, last_error = NULL, started_at = now(), finished_at = NULL, updated_at = now()"
                " FROM next WHERE jobs.id = next.id RETURNING jobs.id, next.was_paused",
                {"caps": capabilities, "w": worker_id, "lease": lease_minutes, "kinds": kinds,
                 "busy": busy or []},
            )
            row = await cur.fetchone()
            if not row:
                return None
            await conn.execute(
                "INSERT INTO events (job_id, worker_id, kind, payload) VALUES (%s, %s, 'claimed', %s)",
                (row["id"], worker_id, Jsonb({"resumes": row["was_paused"]} if row["was_paused"] else {})),
            )
        job = await self.job_get(row["id"])
        if job is not None:
            job["resumed_from"] = row["was_paused"]
        return job

    async def job_prepared(self, job_id: int, branch: str, base_commit: str, workdir: str) -> None:
        await self._exec(
            "UPDATE jobs SET branch = %s, base_commit = %s, workdir = %s, updated_at = now() WHERE id = %s",
            (branch, base_commit, workdir, job_id),
        )

    async def job_started(self, job_id: int, container_id: str) -> None:
        await self._exec(
            "UPDATE jobs SET container_id = %s, updated_at = now() WHERE id = %s", (container_id, job_id)
        )

    async def job_renew_lease(self, job_id: int, log_tail: str | None = None,
                              lease_minutes: int = LEASE_MINUTES) -> str | None:
        """Extend the lease of a running job; returns its status (cancelled means stop it)."""
        row = await self._one(
            "UPDATE jobs SET lease_expires_at = CASE WHEN status = 'claimed'"
            "   THEN now() + make_interval(mins => %s) ELSE lease_expires_at END,"
            " log_tail = COALESCE(%s, log_tail) WHERE id = %s RETURNING status",
            (lease_minutes, log_tail, job_id),
        )
        return row["status"] if row else None

    async def job_finish(self, job_id: int, status: str, *, report: dict | None = None, log_tail: str | None = None,
                         error: str | None = None) -> bool:
        """Record the end of a run, unless the job was cancelled meanwhile."""
        n = await self._exec(
            "UPDATE jobs SET status = %s, report = COALESCE(%s, report), log_tail = COALESCE(%s, log_tail),"
            " last_error = %s, lease_expires_at = NULL, interruptions = 0, finished_at = now(), updated_at = now()"
            " WHERE id = %s AND status = 'claimed'",
            (status, Jsonb(report) if report is not None else None, log_tail, error, job_id),
        )
        if n:
            await self.notify("job")
        return n == 1

    async def job_requeue(self, job_id: int, pause_reason: str, error: str | None = None) -> bool:
        """A claimed job goes back to ready for any worker, keeping its workspace."""
        n = await self._exec(
            "UPDATE jobs SET status = 'ready', pause_reason = %s, last_error = %s, container_id = NULL,"
            " lease_expires_at = NULL, updated_at = now() WHERE id = %s AND status = 'claimed'",
            (pause_reason, error, job_id),
        )
        if n:
            await self.notify("job")
        return n == 1

    async def job_handoff(self, job_id: int, pause_reason: str, error: str, log_tail: str | None = None, *,
                          report: dict | None = None, max_handoffs: int | None = None) -> str | None:
        """A run that stopped with its work committed and a handoff written (a quota,
        85% of its budget, a stop request): the job goes back to ready for any worker,
        with one more handoff and the same attempt number. Past max_handoffs it waits
        in review instead, for the planner to split it. Returns the new status, or
        None if the job was no longer claimed."""
        row = await self._one(
            "UPDATE jobs SET"
            " status = CASE WHEN handoff_count + 1 > %(max)s THEN 'in_review' ELSE 'ready' END,"
            " pause_reason = CASE WHEN handoff_count + 1 > %(max)s THEN NULL ELSE %(reason)s END,"
            " last_error = CASE WHEN handoff_count + 1 > %(max)s"
            "   THEN 'handed off ' || (handoff_count + 1) || ' times: split it into smaller jobs (' || %(error)s || ')'"
            "   ELSE %(error)s END,"
            " finished_at = CASE WHEN handoff_count + 1 > %(max)s THEN now() ELSE finished_at END,"
            " handoff_count = handoff_count + 1, interruptions = 0, report = COALESCE(%(report)s, report),"
            " log_tail = COALESCE(%(tail)s, log_tail), container_id = NULL, lease_expires_at = NULL,"
            " updated_at = now() WHERE id = %(id)s AND status = 'claimed' RETURNING status",
            {"max": max_handoffs if max_handoffs is not None else 1_000_000, "reason": pause_reason,
             "error": error, "report": Jsonb(report) if report is not None else None, "tail": log_tail,
             "id": job_id},
        )
        if row:
            await self.notify("job")
        return row["status"] if row else None

    async def job_interrupted(self, job_id: int, requeue_error: str, fail_error: str, max_in_a_row: int,
                              log_tail: str | None = None, pause_reason: str = "killed") -> str | None:
        """A container killed from outside (or by its memory cap: 'oom'), with no
        report: back to ready, unless that is the max_in_a_row-th time in a row,
        then failed. Returns the job's new status, or None if it was no longer claimed."""
        row = await self._one(
            "UPDATE jobs SET"
            " status = CASE WHEN interruptions + 1 >= %(max)s THEN 'failed' ELSE 'ready' END,"
            " pause_reason = CASE WHEN interruptions + 1 >= %(max)s THEN NULL ELSE %(reason)s END,"
            " last_error = CASE WHEN interruptions + 1 >= %(max)s THEN %(fail)s ELSE %(requeue)s END,"
            " finished_at = CASE WHEN interruptions + 1 >= %(max)s THEN now() ELSE finished_at END,"
            " interruptions = CASE WHEN interruptions + 1 >= %(max)s THEN 0 ELSE interruptions + 1 END,"
            " log_tail = COALESCE(%(tail)s, log_tail), container_id = NULL, lease_expires_at = NULL, updated_at = now()"
            " WHERE id = %(id)s AND status = 'claimed' RETURNING status",
            {"max": max_in_a_row, "fail": fail_error, "requeue": requeue_error, "tail": log_tail, "id": job_id,
             "reason": pause_reason},
        )
        if row:
            await self.notify("job")
        return row["status"] if row else None

    async def jobs_claimed(self) -> list[dict]:
        return await self._all(f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.status = 'claimed' ORDER BY j.id")

    async def jobs_requeue_expired(self, running: list[int] | None = None) -> list[int]:
        """Claimed jobs nobody renews any more go back to ready; never one this dispatcher runs."""
        rows = await self._all(
            "UPDATE jobs SET status = 'ready', pause_reason = 'lease_expired', container_id = NULL,"
            " lease_expires_at = NULL, updated_at = now()"
            " WHERE status = 'claimed' AND lease_expires_at < now() AND NOT (id = ANY(%s::bigint[])) RETURNING id",
            (running or [],),
        )
        return [r["id"] for r in rows]

    async def job_retry(self, job_id: int, feedback: str | None = None) -> bool:
        n = await self._exec(
            "UPDATE jobs SET status = 'retry', pre_review = CASE WHEN kind = 'chat' THEN pre_review END, planner_feedback = COALESCE(%s, planner_feedback),"
            " worker_id = NULL, interruptions = 0, updated_at = now()"
            " WHERE id = %s AND status IN ('in_review', 'failed', 'cancelled')",
            (feedback or None, job_id),
        )
        if n:
            await self.event(job_id, None, "retry", {"feedback": bool(feedback)})
            await self.notify("job")
        return n == 1

    async def job_accept(self, job_id: int, by: str) -> bool:
        """The planner or an admin accepts a reviewed job: jobs that depend on it can start."""
        n = await self._exec(
            "UPDATE jobs SET status = 'accepted', updated_at = now() WHERE id = %s AND status = 'in_review'",
            (job_id,))
        if n:
            await self.event(job_id, None, "accepted", {"by": by})
            await self.notify("job")
        return n == 1

    async def jobs_closed(self, ids: list[int]) -> list[dict]:
        """Which of these jobs are accepted or cancelled, with their branch."""
        return await self._all("SELECT id, branch FROM jobs"
                               " WHERE id = ANY(%s) AND status IN ('accepted', 'cancelled')", (ids,))

    async def idea_convert(self, idea_id: int, by: str, project_id: int, title: str, goal: str, context: str,
                           done_criteria: str, capability: str) -> int | None:
        """Accept an idea in review and create its work job, both or neither. None: the
        idea is no longer in review (dismissed, or converted by another click)."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE jobs SET status = 'accepted', updated_at = now()"
                " WHERE id = %s AND kind = 'idea' AND status = 'in_review'", (idea_id,))
            if cur.rowcount != 1:
                return None
            cur = await conn.execute(
                "INSERT INTO jobs (project_id, title, goal, context, done_criteria, capability, kind)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'work') RETURNING id",
                (project_id, title, goal, context, done_criteria, capability))
            row = await cur.fetchone()
            new_id = row["id"] if isinstance(row, dict) else row[0]
        await self.event(idea_id, None, "accepted", {"by": by, "job": new_id})
        await self.event(new_id, None, "created", {"idea": idea_id})
        await self.notify("job")
        return new_id

    async def jobs_create(self, project_id: int, jobs: list[dict], parent_id: int | None = None) -> list[int]:
        """Create a batch of jobs in one transaction. depends_on holds job ids, or
        "#n" for the n-th job of this batch (1-based, earlier jobs only, so no cycles).
        Each job dict is already checked: title, goal, context, done_criteria,
        capability, priority, token_budget, depends_on."""
        ids: list[int] = []
        async with self.pool.connection() as conn, conn.transaction():
            parent_kind = None
            if parent_id is not None:
                cur = await conn.execute("SELECT kind FROM jobs WHERE id = %s AND project_id = %s", (parent_id, project_id))
                parent = await cur.fetchone()
                if parent:
                    parent_kind = parent["kind"]
            for job in jobs:
                deps = [ids[int(d[1:]) - 1] if isinstance(d, str) else int(d) for d in job.get("depends_on") or []]
                child = {**job, "kind": parent_kind or job.get("kind", "work")}
                cur = await conn.execute(INSERT_JOB, job_values(project_id, parent_id, child, deps))
                ids.append((await cur.fetchone())["id"])
                await conn.execute("INSERT INTO events (job_id, kind, payload) VALUES (%s, 'created', %s)",
                                   (ids[-1], Jsonb({"parent": parent_id} if parent_id else {})))
        await self.notify("job")
        return ids

    async def job_split(self, job_id: int, jobs: list[dict], by: str) -> list[int] | None:
        """Replace a job that is not running by smaller ones. Jobs that waited for it
        wait for all of its parts instead. Returns the new ids, or None if it cannot be split."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE jobs SET status = 'split', lease_expires_at = NULL, updated_at = now() WHERE id = %s"
                " AND status IN ('ready', 'retry', 'waiting_input', 'in_review', 'failed', 'cancelled')"
                " RETURNING project_id, kind", (job_id,))
            row = await cur.fetchone()
            if not row:
                return None
            ids: list[int] = []
            for job in jobs:
                deps = [ids[int(d[1:]) - 1] if isinstance(d, str) else int(d) for d in job.get("depends_on") or []]
                child = {**job, "kind": row["kind"]}
                cur = await conn.execute(INSERT_JOB, job_values(row["project_id"], job_id, child, deps))
                ids.append((await cur.fetchone())["id"])
            await conn.execute(
                "UPDATE jobs SET depends_on = array_remove(depends_on, %(old)s) || %(new)s::bigint[], updated_at = now()"
                " WHERE %(old)s = ANY(depends_on) AND NOT (id = ANY(%(new)s::bigint[]))", {"old": job_id, "new": ids})
            await conn.execute("INSERT INTO events (job_id, kind, payload) VALUES (%s, 'split', %s)",
                               (job_id, Jsonb({"into": ids, "by": by})))
        await self.notify("job")
        return ids

    async def job_answer(self, job_id: int, answers: list[str], by: str) -> bool:
        """Your answers to a job's questions: they become its report, and the job goes
        to review, where the planner reads them (and the jobs that depend on it get
        them in their prompt)."""
        job = await self.job_get(job_id)
        if not job or job["status"] != "waiting_input" or not job.get("questions"):
            return False
        pairs = [{"question": q, "answer": a} for q, a in zip(job["questions"], answers, strict=False)]
        report = {"outcome": "answered", "answers": pairs, "answered_by": by[:100]}
        n = await self._exec(
            "UPDATE jobs SET status = 'in_review', report = %s, last_error = NULL, finished_at = now(),"
            " updated_at = now() WHERE id = %s AND status = 'waiting_input'", (Jsonb(report), job_id))
        if n:
            await self.event(job_id, None, "answered", {"by": by[:100], "answers": len(pairs)})
            await self.notify("job")
        return n == 1

    async def job_answers_for(self, ids: list[int]) -> list[dict]:
        """The answered questions among these jobs (a job's dependencies), oldest first."""
        if not ids:
            return []
        rows = await self._all(
            "SELECT id, title, report FROM jobs WHERE id = ANY(%s) AND questions IS NOT NULL"
            " AND report ? 'answers' ORDER BY id", (list(ids),))
        return [{"job": r["id"], "title": r["title"], "answers": r["report"].get("answers") or []} for r in rows]

    async def job_diff_save(self, job_id: int, diff: str, truncated: bool, head: str | None) -> None:
        await self._exec(
            "INSERT INTO job_diffs (job_id, diff, truncated, head) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (job_id) DO UPDATE SET diff = EXCLUDED.diff, truncated = EXCLUDED.truncated,"
            " head = EXCLUDED.head, updated_at = now()", (job_id, diff, truncated, head))

    async def job_diff_get(self, job_id: int) -> dict | None:
        return await self._one("SELECT * FROM job_diffs WHERE job_id = %s", (job_id,))

    async def job_graph(self, project_id: int, limit: int = 300) -> list[dict]:
        """The project's jobs for its task graph (newest `limit`), without the big columns."""
        return await self._all(
            "SELECT j.id, j.parent_id, j.title, j.status, j.depends_on, j.capability, j.questions IS NOT NULL"
            " AS has_questions, w.name AS worker_name FROM jobs j LEFT JOIN workers w ON w.id = j.worker_id"
            " WHERE j.project_id = %s ORDER BY j.id DESC LIMIT %s", (project_id, limit))

    async def job_branches(self, ids: list[int]) -> list[str]:
        """The branches of these jobs, oldest first (a job without one is left out)."""
        if not ids:
            return []
        rows = await self._all("SELECT branch FROM jobs WHERE id = ANY(%s) AND branch IS NOT NULL ORDER BY id",
                               (list(ids),))
        return [row["branch"] for row in rows]

    async def job_cancel(self, job_id: int) -> bool:
        """Take a job out of the work. A running one is stopped by the dispatcher; one
        in review or failed is dropped (a duplicate, an idea abandoned). It keeps its
        history, and Retry brings it back."""
        n = await self._exec(
            "UPDATE jobs SET status = 'cancelled', lease_expires_at = NULL, updated_at = now()"
            " WHERE id = %s AND status IN ('ready', 'retry', 'waiting_input', 'claimed', 'in_review', 'failed')",
            (job_id,),
        )
        if n:
            await self.event(job_id, None, "cancelled", {})
            await self.notify("job")
        return n == 1

    # ---------- workers ----------

    async def workers_sync(self, entries: list[dict]) -> None:
        """Upsert the workers read from their files; a worker whose file is gone
        becomes 'removed' and keeps its history. A working or sleeping worker keeps
        that state while its file still allows it to run."""
        slugs = [e["slug"] for e in entries]
        async with self.pool.connection() as conn, conn.transaction():
            for e in entries:
                await conn.execute(
                    "INSERT INTO workers (slug, name, adapter, image, config_file, config, capabilities,"
                    "  max_running, cost_class, status, last_error, file_mtime)"
                    " VALUES (%(slug)s, %(name)s, %(adapter)s, %(image)s, %(config_file)s, %(config)s,"
                    "  %(capabilities)s, %(max_running)s, %(cost_class)s, %(status)s, %(last_error)s, %(file_mtime)s)"
                    " ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name, adapter = EXCLUDED.adapter,"
                    "  image = EXCLUDED.image, config_file = EXCLUDED.config_file, config = EXCLUDED.config,"
                    "  capabilities = EXCLUDED.capabilities, max_running = EXCLUDED.max_running,"
                    "  cost_class = EXCLUDED.cost_class, file_mtime = EXCLUDED.file_mtime, updated_at = now(),"
                    "  status = CASE WHEN EXCLUDED.status = 'idle' AND workers.status IN ('working', 'sleeping')"
                    "                THEN workers.status"
                    # switched off, then on again: it still waits for its quota
                    "                WHEN EXCLUDED.status = 'idle' AND workers.available_at > now() THEN 'sleeping'"
                    "                ELSE EXCLUDED.status END,"
                    "  last_error = CASE WHEN EXCLUDED.status = 'idle' AND workers.status IN ('working', 'sleeping')"
                    "                THEN workers.last_error ELSE EXCLUDED.last_error END",
                    {**e, "config": Jsonb(e["config"])},
                )
            await conn.execute(
                "UPDATE workers SET status = 'removed', updated_at = now()"
                " WHERE status <> 'removed' AND NOT (slug = ANY(%s))",
                (slugs,),
            )

    WORKER_COLUMNS = (
        "w.*, (SELECT count(*) FROM jobs j WHERE j.worker_id = w.id AND j.status = 'claimed') AS running,"
        " (SELECT min(j.id) FROM jobs j WHERE j.worker_id = w.id AND j.status = 'claimed') AS running_job,"
        " t.id AS test_id, t.status AS test_status, t.error AS test_error, t.result AS test_result,"
        " t.finished_at AS test_at,"
        " l.id AS login_id, l.status AS login_status, l.kind AS login_kind, l.finished_at AS login_at"
        " FROM workers w"
        " LEFT JOIN LATERAL (SELECT * FROM worker_tasks x WHERE x.worker_id = w.id AND x.kind = 'test'"
        "                    ORDER BY x.id DESC LIMIT 1) t ON true"
        " LEFT JOIN LATERAL (SELECT * FROM worker_tasks x WHERE x.worker_id = w.id AND x.kind IN ('login', 'logout')"
        "                    ORDER BY x.id DESC LIMIT 1) l ON true"
    )

    async def workers_list(self, include_removed: bool = True) -> list[dict]:
        return await self._all(
            f"SELECT {self.WORKER_COLUMNS} WHERE %s OR w.status <> 'removed'"
            " ORDER BY w.status = 'removed', w.name",
            (include_removed,),
        )

    async def worker_capability_records(self) -> list[dict]:
        """Finished job history and per-attempt run times by final worker and capability."""
        return await self._all(
            "WITH finished_jobs AS ("
            " SELECT j.*, w.config FROM jobs j JOIN workers w ON w.id = j.worker_id"
            " WHERE j.attempts > 0 AND j.status IN ('in_review', 'accepted', 'split', 'failed', 'cancelled')"
            " AND j.kind <> 'idea' AND j.kind NOT LIKE 'drill%' AND j.capability <> 'drill'"
            " AND w.adapter <> 'drill' AND left(w.slug, 6) <> 'drill-'"
            "), time_jobs AS ("
            " SELECT * FROM finished_jobs WHERE status <> 'cancelled'"
            "), attempt_pairs AS ("
            " SELECT j.id AS job_id, j.worker_id, j.capability, start_event.at AS started_at,"
            " finish_event.at AS finished_at,"
            " EXTRACT(EPOCH FROM (finish_event.at - start_event.at))::float8 AS duration_seconds"
            " FROM time_jobs j"
            " JOIN events start_event ON start_event.job_id = j.id AND start_event.worker_id = j.worker_id"
            "   AND start_event.kind = 'started'"
            " JOIN LATERAL ("
            "   SELECT e.id, e.at FROM events e"
            "   WHERE e.job_id = j.id AND e.worker_id = start_event.worker_id"
            "     AND e.id > start_event.id AND e.kind IN ('report', 'failed')"
            "     AND NOT EXISTS (SELECT 1 FROM events next_start"
            "       WHERE next_start.job_id = j.id AND next_start.worker_id = start_event.worker_id"
            "         AND next_start.kind = 'started' AND next_start.id > start_event.id AND next_start.id < e.id)"
            "   ORDER BY e.id LIMIT 1"
            " ) finish_event ON TRUE"
            "), duration_samples AS ("
            " SELECT job_id, worker_id, capability, duration_seconds FROM attempt_pairs"
            " WHERE duration_seconds >= 10"
            " UNION ALL"
            " SELECT j.id, j.worker_id, j.capability,"
            " EXTRACT(EPOCH FROM (j.finished_at - j.started_at))::float8"
            " FROM time_jobs j"
            " WHERE j.started_at IS NOT NULL AND j.finished_at IS NOT NULL"
            "   AND EXTRACT(EPOCH FROM (j.finished_at - j.started_at)) >= 10"
            "   AND COALESCE(j.report->>'outcome', '') NOT IN ('quota', 'handoff')"
            "   AND NOT EXISTS (SELECT 1 FROM attempt_pairs p WHERE p.job_id = j.id)"
            "), history AS ("
            " SELECT j.worker_id, j.capability, count(*)::int AS runs,"
            " count(*) FILTER (WHERE j.status = 'accepted')::int AS accepted,"
            " count(*) FILTER (WHERE j.status = 'accepted' AND j.attempts = 1)::int AS first_try,"
            " count(*) FILTER (WHERE j.attempts > 1)::int AS came_back,"
            " count(*) FILTER (WHERE (j.status IN ('split', 'failed')"
            "   OR (j.status = 'cancelled' AND j.attempts > 0) OR j.report->>'outcome' = 'error')"
            "   AND COALESCE(j.report->>'outcome', '') NOT IN ('quota', 'handoff'))::int AS failed,"
            " avg(j.attempts)::float8 AS average_attempts"
            " FROM finished_jobs j GROUP BY j.worker_id, j.capability"
            "), worker_times AS ("
            " SELECT worker_id, capability,"
            " percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_seconds / 60.0::float8) AS median_minutes,"
            " count(*)::int AS timed_runs"
            " FROM duration_samples GROUP BY worker_id, capability"
            "), capability_times AS ("
            " SELECT capability,"
            " percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_seconds / 60.0::float8) AS capability_median_minutes,"
            " count(DISTINCT worker_id)::int AS workers_with_data"
            " FROM duration_samples GROUP BY capability"
            ")"
            " SELECT h.*, wt.median_minutes, COALESCE(wt.timed_runs, 0)::int AS timed_runs,"
            " ct.capability_median_minutes, COALESCE(ct.workers_with_data, 0)::int AS workers_with_data,"
            " COALESCE((w.config->'limits'->>'job_minutes')::float8, 60.0) AS job_minutes"
            " FROM history h JOIN workers w ON w.id = h.worker_id"
            " LEFT JOIN worker_times wt ON wt.worker_id = h.worker_id AND wt.capability = h.capability"
            " LEFT JOIN capability_times ct ON ct.capability = h.capability"
        )

    async def worker_capability_gaps(self) -> list[dict]:
        """Queued jobs whose capability no enabled, non-drill worker currently has."""
        return await self._all(
            "SELECT j.id, j.capability FROM jobs j"
            " WHERE j.status IN ('ready', 'retry') AND j.kind <> 'idea' AND j.kind NOT LIKE 'drill%'"
            " AND j.capability <> 'drill'"
            " AND NOT EXISTS (SELECT 1 FROM workers w"
            "   WHERE w.status <> 'removed' AND w.adapter <> 'drill' AND left(w.slug, 6) <> 'drill-'"
            "     AND w.config->'enabled' = 'true'::jsonb AND w.capabilities @> ARRAY[j.capability])"
            " ORDER BY j.capability, j.id"
        )

    async def worker_by_slug(self, slug: str) -> dict | None:
        return await self._one(f"SELECT {self.WORKER_COLUMNS} WHERE w.slug = %s", (slug,))

    async def worker_get(self, worker_id: int) -> dict | None:
        return await self._one(f"SELECT {self.WORKER_COLUMNS} WHERE w.id = %s", (worker_id,))

    async def worker_set_status(self, worker_id: int, status: str, error: str | None = None) -> None:
        """idle and working never replace a state set meanwhile (sleeping, disabled, locked...)."""
        keep = ["sleeping", "disabled", "locked", "removed"] if status in ("idle", "working") else []
        await self._exec(
            "UPDATE workers SET status = %s, last_error = %s, updated_at = now()"
            " WHERE id = %s AND NOT (status = ANY(%s))", (status, error, worker_id, keep))

    async def worker_sleep(self, worker_id: int, until: datetime, wake_check: bool, note: str) -> None:
        """A quota error: the worker takes no job before `until`. A disabled, locked or
        removed worker keeps that status, but still waits for its quota."""
        await self._exec(
            "UPDATE workers SET available_at = %(until)s, resets_at = %(until)s, quota_hits = quota_hits + 1,"
            " wake_check = %(check)s,"
            " last_error = CASE WHEN status IN ('idle', 'working', 'sleeping') THEN %(note)s ELSE last_error END,"
            " status = CASE WHEN status IN ('idle', 'working', 'sleeping') THEN 'sleeping' ELSE status END,"
            " updated_at = now() WHERE id = %(id)s",
            {"until": until, "check": wake_check, "note": note, "id": worker_id},
        )
        await self.notify("worker")

    async def worker_wake(self, worker_id: int, quota_ok: bool) -> bool:
        """A sleeping worker may take jobs again. quota_ok: a request just went through,
        so the back-off starts again from its first step next time."""
        n = await self._exec(
            "UPDATE workers SET status = 'idle', last_error = NULL, available_at = LEAST(available_at, now()),"
            " last_quota_reset_at = now(), resets_at = NULL, wake_check = false,"
            " quota_hits = CASE WHEN %s THEN 0 ELSE quota_hits END, updated_at = now()"
            " WHERE id = %s AND status = 'sleeping'",
            (quota_ok, worker_id),
        )
        if n:
            await self.notify("worker")
        return n == 1

    async def worker_quota_ok(self, worker_id: int) -> None:
        """A run ended without a quota error: the next one backs off from 15 minutes again."""
        await self._exec("UPDATE workers SET quota_hits = 0 WHERE id = %s AND quota_hits > 0", (worker_id,))

    async def workers_due(self) -> list[dict]:
        """Sleeping workers whose time has come."""
        return await self._all("SELECT * FROM workers WHERE status = 'sleeping' AND available_at <= now() ORDER BY id")

    # ---------- worker tasks: test, login, logout ----------

    async def wtask_create(self, worker_id: int, kind: str, requested_by: str = "") -> int:
        """File a task for the dispatcher; if one of this kind is already open, return it."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO worker_tasks (worker_id, kind, requested_by) VALUES (%s, %s, %s)"
                " ON CONFLICT (worker_id, kind) WHERE status IN ('pending', 'running') DO NOTHING RETURNING id",
                (worker_id, kind, requested_by),
            )
            row = await cur.fetchone()
            if row is None:
                cur = await conn.execute(
                    "SELECT id FROM worker_tasks WHERE worker_id = %s AND kind = %s"
                    " AND status IN ('pending', 'running')", (worker_id, kind))
                row = await cur.fetchone()
        await self.notify("worker_task")
        return row["id"]

    async def wtask_get(self, task_id: int) -> dict | None:
        return await self._one(
            "SELECT t.*, w.slug AS worker_slug, w.name AS worker_name FROM worker_tasks t"
            " JOIN workers w ON w.id = t.worker_id WHERE t.id = %s", (task_id,))

    async def wtask_latest(self, worker_id: int, kinds: tuple[str, ...]) -> dict | None:
        return await self._one(
            "SELECT * FROM worker_tasks WHERE worker_id = %s AND kind = ANY(%s) ORDER BY id DESC LIMIT 1",
            (worker_id, list(kinds)))

    async def patch_failures_since(self, since) -> int:
        row = await self._one("SELECT count(*) AS n FROM patch_runs WHERE started_at >= %s"
                              " AND result IN ('failed', 'rolled_back')", (since,))
        return int((row or {}).get("n") or 0)

    async def patch_log_last(self) -> str | None:
        row = await self._one("SELECT log FROM patch_runs ORDER BY id DESC LIMIT 1")
        return (row or {}).get("log")

    async def wtask_last_done(self, worker_id: int, kind: str) -> dict | None:
        """The last finished task of this kind that succeeded (a Log in or a Test that passed)."""
        return await self._one(
            "SELECT * FROM worker_tasks WHERE worker_id = %s AND kind = %s AND status = 'done'"
            " ORDER BY id DESC LIMIT 1", (worker_id, kind))

    async def wtask_claim(self) -> dict | None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE worker_tasks SET status = 'running', started_at = now() WHERE id = ("
                " SELECT id FROM worker_tasks WHERE status = 'pending' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)"
                " RETURNING *"
            )
            return await cur.fetchone()

    async def wtask_output(self, task_id: int, output: str) -> str | None:
        """Save the live output; returns the task's status (cancelled means stop it)."""
        row = await self._one(
            "UPDATE worker_tasks SET output = %s WHERE id = %s RETURNING status", (output, task_id))
        return row["status"] if row else None

    async def wtask_finish(self, task_id: int, ok: bool, output: str, result: dict | None,
                           error: str | None) -> None:
        await self._exec(
            "UPDATE worker_tasks SET status = CASE WHEN status = 'cancelled' THEN 'cancelled' ELSE %s END,"
            " output = %s, result = %s, error = %s, finished_at = now() WHERE id = %s",
            ("done" if ok else "failed", output, Jsonb(result) if result is not None else None, error, task_id),
        )

    async def wtask_cancel(self, task_id: int) -> bool:
        n = await self._exec(
            "UPDATE worker_tasks SET status = 'cancelled', error = 'cancelled from the website',"
            " finished_at = CASE WHEN status = 'pending' THEN now() ELSE finished_at END"
            " WHERE id = %s AND status IN ('pending', 'running')", (task_id,))
        if n:
            await self.notify("worker_task")
        return n == 1

    async def wtasks_interrupted(self) -> int:
        return await self._exec(
            "UPDATE worker_tasks SET status = CASE WHEN status = 'cancelled' THEN 'cancelled' ELSE 'failed' END,"
            " error = COALESCE(error, 'interrupted by a dispatcher restart'), finished_at = now()"
            " WHERE status = 'running' OR (status = 'cancelled' AND finished_at IS NULL)"
        )

    # ---------- the VM's state (Status page) ----------

    async def stats_save(self, snapshot: dict) -> None:
        await self._exec(
            "INSERT INTO city_state (key, value) VALUES ('vm_stats', %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (Jsonb(snapshot),),
        )

    async def stats_get(self) -> dict | None:
        """The dispatcher's last snapshot, with when it was saved."""
        row = await self._one("SELECT value, updated_at FROM city_state WHERE key = 'vm_stats'")
        return {**row["value"], "saved_at": row["updated_at"]} if row else None

    # ---------- the paid lock and spend ----------

    async def paid_confirmation(self) -> dict | None:
        """The typed PAID confirmation (first lock, with allow_paid_workers), or None."""
        row = await self._one("SELECT value, updated_at FROM city_state WHERE key = 'paid_unlock'")
        return {**row["value"], "at": row["updated_at"]} if row else None

    async def paid_confirm(self, admin_name: str) -> None:
        await self._exec(
            "INSERT INTO city_state (key, value) VALUES ('paid_unlock', %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (Jsonb({"by": admin_name}),),
        )
        await self.notify("workers")

    async def paid_lock(self) -> bool:
        n = await self._exec("DELETE FROM city_state WHERE key = 'paid_unlock'")
        if n:
            await self.notify("workers")
        return n == 1

    async def spend_add(self, worker_id: int, eur: float, estimated: bool, note: str = "",
                        job_id: int | None = None, task_id: int | None = None) -> None:
        await self._exec(
            "INSERT INTO spend (worker_id, job_id, task_id, eur, estimated, note) VALUES (%s, %s, %s, %s, %s, %s)",
            (worker_id, job_id, task_id, round(max(0.0, float(eur)), 4), estimated, note[:500]),
        )

    async def spend_month(self) -> dict[str, float]:
        """This calendar month's tracked spend (UTC), per worker slug."""
        rows = await self._all(
            "SELECT w.slug, sum(s.eur) AS eur FROM spend s JOIN workers w ON w.id = s.worker_id"
            " WHERE s.at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' GROUP BY w.slug"
        )
        return {r["slug"]: float(r["eur"]) for r in rows}

    # ---------- small pieces of state ----------

    async def state_get(self, key: str) -> dict | None:
        row = await self._one("SELECT value, updated_at FROM city_state WHERE key = %s", (key,))
        # The row's time as "at", unless the value stores its own "at" (an ISO string).
        return {"at": row["updated_at"], **row["value"]} if row else None

    async def state_set(self, key: str, value: dict) -> None:
        # state_get adds the row's updated_at as "at" (a datetime): drop it when a read value is
        # written back, or Jsonb cannot serialize it.
        if isinstance(value.get("at"), datetime):
            value = {k: v for k, v in value.items() if k != "at"}
        await self._exec(
            "INSERT INTO city_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (key, Jsonb(value)),
        )

    async def state_delete(self, key: str) -> bool:
        return await self._exec("DELETE FROM city_state WHERE key = %s", (key,)) == 1

    async def push_subscriptions(self) -> list[dict]:
        return await self._all("SELECT endpoint, p256dh, auth FROM push_subscriptions ORDER BY id")

    async def push_subscription_add(self, endpoint: str, p256dh: str, auth: str, admin_id: int | None = None) -> None:
        await self._exec(
            "INSERT INTO push_subscriptions (endpoint, p256dh, auth, admin_id)"
            " VALUES (%s, %s, %s, (SELECT id FROM admins WHERE id = %s))"
            " ON CONFLICT (endpoint) DO UPDATE SET p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth,"
            " admin_id = EXCLUDED.admin_id", (endpoint, p256dh, auth, admin_id),
        )

    async def push_queue_add(self, title: str, body: str, url: str) -> None:
        await self._exec("INSERT INTO push_queue (title, body, url) VALUES (%s, %s, %s)", (title, body, url))

    async def push_queue_waiting(self) -> int:
        row = await self._one("SELECT count(*) AS n FROM push_queue")
        return int(row["n"])

    async def push_queue_take(self) -> list[dict]:
        rows = await self._all("DELETE FROM push_queue RETURNING id, title, body, url,"
                               " created_at > now() - interval '1 hour' AS fresh")
        return [r for r in sorted(rows, key=lambda r: r["id"]) if r["fresh"]]

    async def push_subscription_delete(self, endpoint: str) -> None:
        await self._exec("DELETE FROM push_subscriptions WHERE endpoint = %s", (endpoint,))

    # ---------- the city map: live state, pause, previews ----------

    async def live_save(self, key: str, value: dict) -> None:
        """The dispatcher's live snapshot (every 2 s) in an unlogged table: no WAL."""
        await self._exec(
            "INSERT INTO live_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()", (key, Jsonb(value)))

    async def live_get(self, key: str = "live") -> dict | None:
        row = await self._one("SELECT value, updated_at, now() AS db_now FROM live_state WHERE key = %s", (key,))
        if not row:
            return None
        return {**row["value"], "saved_at": row["updated_at"], "age_s": (row["db_now"] - row["updated_at"]).total_seconds()}

    async def live_minutes_add(self, rows: list[tuple]) -> None:
        if not rows:
            return
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO live_minutes (at, kind, name, state, rx_bps, tx_bps, cpu, mem)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", rows)

    async def live_minutes_prune(self, days: int = LIVE_KEEP_DAYS) -> int:
        return await self._exec("DELETE FROM live_minutes WHERE at < now() - make_interval(days => %s)", (days,))

    async def live_minutes_for(self, kind: str, name: str, hours: int = 24) -> list[dict]:
        return await self._all(
            "SELECT at, state, rx_bps, tx_bps, cpu, mem FROM live_minutes WHERE kind = %s AND name = %s"
            " AND at > now() - make_interval(hours => %s) ORDER BY at", (kind, name, hours))

    async def city_pause(self, by: str) -> None:
        """Pause the whole city: no job or preview build starts; running ones finish."""
        await self.state_set("city_paused", {"by": by[:100]})
        await self.notify("claims")

    async def city_resume(self) -> bool:
        done = await self.state_delete("city_paused")
        if done:
            await self.notify("claims")
        return done

    async def city_paused(self) -> dict | None:
        return await self.state_get("city_paused")

    async def preview_request(self, job_id: int, by: str) -> bool:
        """Ask for a (new) preview build; False while one is waiting or building."""
        n = await self._exec(
            "INSERT INTO previews (job_id, requested_by) VALUES (%s, %s)"
            " ON CONFLICT (job_id) DO UPDATE SET status = 'pending', requested_by = EXCLUDED.requested_by,"
            " error = NULL, log = '', created_at = now(), started_at = NULL, finished_at = NULL"
            " WHERE previews.status NOT IN ('pending', 'building')", (job_id, by[:100]))
        if n:
            await self.notify("preview")
        return n == 1

    async def preview_get(self, job_id: int) -> dict | None:
        return await self._one("SELECT * FROM previews WHERE job_id = %s", (job_id,))

    async def preview_claim(self) -> dict | None:
        return await self._one(
            "UPDATE previews SET status = 'building', started_at = now() WHERE job_id = ("
            " SELECT job_id FROM previews WHERE status = 'pending' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)"
            " RETURNING *")

    async def preview_output(self, job_id: int, log: str) -> None:
        await self._exec("UPDATE previews SET log = %s WHERE job_id = %s AND status = 'building'", (log, job_id))

    async def preview_finish(self, job_id: int, ok: bool, log: str, error: str | None = None,
                             head: str | None = None) -> None:
        await self._exec(
            "UPDATE previews SET status = %s, log = %s, error = %s, head = COALESCE(%s, head), finished_at = now()"
            " WHERE job_id = %s", ("ready" if ok else "failed", log, (error or None) and error[:2000], head, job_id))
        await self.job_review_news(job_id)

    async def job_review_news(self, job_id: int) -> None:
        """Something the planner waits for arrived on a job in review: the next review sees it as new."""
        await self._exec("UPDATE jobs SET updated_at = now() WHERE id = %s AND status = 'in_review'", (job_id,))

    async def preview_job_ids(self) -> set[int]:
        return {r["job_id"] for r in await self._all("SELECT job_id FROM previews")}

    async def previews_interrupted(self) -> int:
        return await self._exec(
            "UPDATE previews SET status = 'failed', error = 'interrupted by a dispatcher restart: build it again',"
            " finished_at = now() WHERE status = 'building'")

    async def jobs_awaiting_review(self) -> list[dict]:
        """Jobs in review whose build check (if any) is over and whose worker pre-review (if any)
        has answered or waited 6 hours: what an automatic review may take. Review jobs never."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.status = 'in_review' AND p.status <> 'archived'"
            " AND j.kind NOT IN ('review', 'chat', 'idea')"     # ideas wait for the admin
            " AND (b.status IS NULL OR b.status NOT IN ('pending', 'building'))"
            " AND (j.pre_review IS NULL OR j.pre_review->>'status' <> 'pending'"
            "      OR (j.pre_review->>'filed')::timestamptz < now() - interval '6 hours') ORDER BY j.id")

    async def jobs_needing_pre_review(self) -> list[dict]:
        """Work jobs in review with a finished build check and no worker pre-review yet."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.status = 'in_review' AND j.kind = 'work'"
            " AND j.questions IS NULL AND j.pre_review IS NULL AND p.status = 'active'"
            " AND (b.status IS NULL OR b.status NOT IN ('pending', 'building')) ORDER BY j.id LIMIT 20")

    async def pre_reviews_done(self) -> list[dict]:
        """Review jobs that finished (in review, failed or cancelled) and are not collected yet."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.kind = 'review' AND j.status IN ('in_review', 'failed', 'cancelled')"
            " AND j.pre_review IS NULL ORDER BY j.id LIMIT 20")

    async def pre_reviews_orphaned(self) -> list[int]:
        """Unfinished review jobs nobody waits for: their job left review, or a newer one replaced them."""
        rows = await self._all(
            "SELECT r.id FROM jobs r LEFT JOIN jobs t ON t.id = substring(r.title from '^Review #([0-9]+):')::bigint"
            " WHERE r.kind = 'review' AND r.status IN ('ready', 'retry', 'claimed')"
            " AND (t.id IS NULL OR t.status <> 'in_review' OR t.pre_review->>'review_job' IS DISTINCT FROM r.id::text)"
            " AND r.created_at < now() - interval '1 minute'")
        return [row["id"] for row in rows]

    async def job_pre_review_set(self, job_id: int, value: dict, in_report: bool = False) -> None:
        """Keep a pre-review state on a job; with in_report, also under "pre_review" in its report
        (what the planner reads with get_report)."""
        if in_report:
            await self._exec("UPDATE jobs SET pre_review = %s,"
                             " report = coalesce(report, '{}'::jsonb) || jsonb_build_object('pre_review', %s::jsonb)"
                             " WHERE id = %s", (Jsonb(value), Jsonb(value), job_id))
            await self.job_review_news(job_id)
        else:
            await self._exec("UPDATE jobs SET pre_review = %s WHERE id = %s", (Jsonb(value), job_id))

    # ---------- member chat (city/chat.py) ----------

    async def chat_list(self, admin_id: int, limit: int = 100) -> list[dict]:
        rows = await self._all("SELECT m.*, j.status AS job_status FROM chat_messages m LEFT JOIN jobs j ON j.id = m.job_id"
                               " WHERE m.admin_id = %s ORDER BY m.id DESC LIMIT %s", (admin_id, limit))
        return list(reversed(rows))

    async def chat_add(self, admin_id: int, author: str, body: str, job_id: int | None = None,
                       worker: str | None = None) -> int:
        row = await self._one("INSERT INTO chat_messages (admin_id, author, body, job_id, worker)"
                              " VALUES (%s, %s, %s, %s, %s) RETURNING id", (admin_id, author, body, job_id, worker))
        return row["id"]

    async def chat_answer(self, job_id: int) -> dict | None:
        """The answer message of a chat job (from a worker or the city), or None."""
        return await self._one("SELECT * FROM chat_messages WHERE job_id = %s AND author <> 'you' ORDER BY id LIMIT 1",
                               (job_id,))

    async def chat_set_job(self, message_id: int, job_id: int) -> None:
        await self._exec("UPDATE chat_messages SET job_id = %s WHERE id = %s", (job_id, message_id))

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

    # ---------- automatic reviews (the planner, started by the dispatcher) ----------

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

    async def reviews_interrupted(self) -> int:
        return await self._exec(
            "UPDATE planner_reviews SET status = 'failed', error = 'interrupted by a dispatcher restart',"
            " finished_at = now() WHERE status = 'running'")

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
        out["login_attempts"] = await self._exec("DELETE FROM login_attempts WHERE at < now() - interval '90 days'")
        out["events"] = await self._exec(
            "DELETE FROM events WHERE (job_id IS NULL AND kind <> 'quota_hit' AND at < now() - interval '90 days')"
            " OR at < now() - interval '365 days'")
        out["vulns"] = await self._exec(
            "DELETE FROM vulns WHERE status = 'patched' AND patched_at < now() - interval '90 days'")
        return out

    # ---------- automatic issue runs (the repo owner's GitHub issues) ----------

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

    # ---------- security: scans and vulnerabilities ----------

    async def scan_start(self, trigger: str) -> int:
        row = await self._one("INSERT INTO scans (trigger) VALUES (%s) RETURNING id", (trigger,))
        return row["id"]

    async def scan_finish(self, scan_id: int, result: str, summary: dict, log: str) -> None:
        await self._exec(
            "UPDATE scans SET finished_at = now(), result = %s, summary = %s, log = %s WHERE id = %s",
            (result, Jsonb(summary), log[-20000:], scan_id),
        )

    async def scans_recent(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM scans ORDER BY id DESC LIMIT %s", (limit,))

    async def vulns_record(self, component: str, items: list[dict]) -> dict:
        """Replace one component's findings: new ones open, seen ones stay, the ones
        no longer found are patched. Returns {"new": n, "patched": n}."""
        async with self.pool.connection() as conn, conn.transaction():
            keys = []
            new = 0
            for v in items:
                key = (component, v["package"][:200], (v.get("installed") or "")[:100], v["cve"][:100])
                keys.append(key)
                cur = await conn.execute(
                    "INSERT INTO vulns (component, package, installed, cve, fixed_in, severity, kind, title, status)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (component, package, installed, cve) DO UPDATE SET"
                    "  fixed_in = EXCLUDED.fixed_in, severity = EXCLUDED.severity, kind = EXCLUDED.kind,"
                    "  title = EXCLUDED.title, status = EXCLUDED.status, last_seen = now(),"
                    "  patched_at = NULL"
                    " RETURNING (xmax = 0) AS inserted",
                    (*key, (v.get("fixed_in") or "")[:200], v["severity"], (v.get("kind") or "")[:50],
                     (v.get("title") or "")[:300], v.get("status") or "open"),
                )
                row = await cur.fetchone()
                new += bool(row and row["inserted"])
            cur = await conn.execute(
                "UPDATE vulns SET status = 'patched', patched_at = now()"
                " WHERE component = %s AND status <> 'patched'"
                " AND (package, installed, cve) NOT IN (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))",
                (component, [k[1] for k in keys], [k[2] for k in keys], [k[3] for k in keys]),
            )
            return {"new": new, "patched": cur.rowcount}

    async def vulns_forget(self, keep_components: list[str]) -> int:
        """A component the city no longer has (a removed image): its findings are closed."""
        return await self._exec(
            "UPDATE vulns SET status = 'patched', patched_at = now()"
            " WHERE status <> 'patched' AND NOT (component = ANY(%s))", (keep_components,))

    async def vulns_open(self, component: str | None = None, severities: list[str] | None = None,
                         limit: int = 500) -> list[dict]:
        return await self._all(
            "SELECT * FROM vulns WHERE status <> 'patched'"
            " AND (%(c)s::text IS NULL OR component = %(c)s)"
            " AND (%(s)s::text[] IS NULL OR severity = ANY(%(s)s))"
            " ORDER BY array_position(ARRAY['CRITICAL','HIGH','MEDIUM','LOW','UNKNOWN'], severity),"
            "  component, package, cve LIMIT %(n)s",
            {"c": component, "s": severities, "n": limit},
        )

    async def vulns_counts(self) -> dict[str, dict[str, int]]:
        """{component: {severity: open count}}."""
        rows = await self._all(
            "SELECT component, severity, count(*) AS n FROM vulns WHERE status <> 'patched'"
            " GROUP BY component, severity")
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["component"], {})[r["severity"]] = r["n"]
        return out

    async def vulns_patched_recent(self, days: int = 7, limit: int = 50) -> list[dict]:
        return await self._all(
            "SELECT * FROM vulns WHERE status = 'patched' AND patched_at > now() - make_interval(days => %s)"
            " ORDER BY patched_at DESC LIMIT %s", (days, limit))

    # ---------- security: patch runs ----------

    async def patch_start(self, trigger: str) -> int:
        row = await self._one("INSERT INTO patch_runs (trigger) VALUES (%s) RETURNING id", (trigger,))
        return row["id"]

    async def patch_update(self, run_id: int, images: list[dict], log: str,
                           result: str | None = None) -> None:
        await self._exec(
            "UPDATE patch_runs SET images = %s, log = %s,"
            " result = COALESCE(%s, result), finished_at = CASE WHEN %s::text IS NULL THEN NULL ELSE now() END"
            " WHERE id = %s",
            (Jsonb(images), log[-50000:], result, result, run_id),
        )

    async def patch_runs(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM patch_runs ORDER BY id DESC LIMIT %s", (limit,))

    async def patch_running(self) -> dict | None:
        """The newest patch run that is still recent and unfinished."""
        return await self._one(
            "SELECT * FROM patch_runs WHERE result IS NULL"
            " AND started_at > now() - interval '6 hours' ORDER BY started_at DESC LIMIT 1")

    async def patch_run(self, run_id: int) -> dict | None:
        return await self._one("SELECT * FROM patch_runs WHERE id = %s", (run_id,))

    async def patch_interrupted(self) -> int:
        """Runs left without an end by a restart of the security container."""
        return await self._exec(
            "UPDATE patch_runs SET result = 'failed', finished_at = now(),"
            " log = log || E'\\ninterrupted: the security service restarted' WHERE result IS NULL")

    # ---------- security: tasks asked for on the website ----------

    async def stask_create(self, kind: str, requested_by: str, options: dict | None = None) -> int | None:
        """None when a task of this kind is already waiting or running."""
        row = await self._one(
            "INSERT INTO security_tasks (kind, options, requested_by) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING RETURNING id",
            (kind, Jsonb(options or {}), requested_by[:100]),
        )
        return row["id"] if row else None

    async def stask_claim(self, kinds: tuple[str, ...] | list[str], *,
                          exclude_requested_by: tuple[str, ...] | list[str] = (),
                          only_requested_by: tuple[str, ...] | list[str] = ()) -> dict | None:
        """The oldest pending task of these kinds (the security service and the
        tester share the queue, each with its own kinds)."""
        filters = ""
        params: list = [list(kinds)]
        if only_requested_by:
            filters += " AND requested_by = ANY(%s)"
            params.append(list(only_requested_by))
        if exclude_requested_by:
            filters += " AND requested_by <> ALL(%s)"
            params.append(list(exclude_requested_by))
        return await self._one(
            "UPDATE security_tasks SET status = 'running', started_at = now() WHERE id = ("
            " SELECT id FROM security_tasks WHERE status = 'pending' AND kind = ANY(%s)"
            + filters + " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)"
            " RETURNING *", tuple(params))

    async def stask_finish(self, task_id: int, ok: bool, error: str | None = None) -> None:
        await self._exec(
            "UPDATE security_tasks SET status = %s, error = %s, finished_at = now() WHERE id = %s",
            ("done" if ok else "failed", (error or None) and error[:2000], task_id),
        )

    async def stasks_open(self) -> list[dict]:
        return await self._all(
            "SELECT * FROM security_tasks WHERE status IN ('pending', 'running') ORDER BY id")

    async def stask_get(self, task_id: int) -> dict | None:
        return await self._one("SELECT * FROM security_tasks WHERE id = %s", (task_id,))

    async def stasks_recent(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM security_tasks ORDER BY id DESC LIMIT %s", (limit,))

    async def stasks_interrupted(self, kinds: tuple[str, ...] | list[str], who: str = "the security service") -> int:
        return await self._exec(
            "UPDATE security_tasks SET status = 'failed', finished_at = now(),"
            " error = COALESCE(error, %s)"
            " WHERE status = 'running' AND kind = ANY(%s)", (f"interrupted by a restart of {who}", list(kinds)))

    # ---------- security: backups and tool releases ----------

    async def backup_record(self, file: str, size: int, ok: bool, error: str | None = None) -> None:
        await self._exec(
            "INSERT INTO backups (file, bytes, result, error) VALUES (%s, %s, %s, %s)",
            (file, size, "ok" if ok else "failed", (error or None) and error[:2000]),
        )

    async def backups_recent(self, limit: int = 14) -> list[dict]:
        return await self._all("SELECT * FROM backups ORDER BY id DESC LIMIT %s", (limit,))

    async def release_save(self, tool: str, images: str, installed: str, latest: str,
                           latest_at: datetime | None, cooldown_ends: datetime | None,
                           error: str | None = None) -> None:
        await self._exec(
            "INSERT INTO tool_releases (tool, images, installed, latest, latest_at, cooldown_ends, error)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (tool) DO UPDATE SET images = EXCLUDED.images, installed = EXCLUDED.installed,"
            "  latest = CASE WHEN EXCLUDED.error IS NULL THEN EXCLUDED.latest ELSE tool_releases.latest END,"
            "  latest_at = CASE WHEN EXCLUDED.error IS NULL THEN EXCLUDED.latest_at ELSE tool_releases.latest_at END,"
            "  cooldown_ends = CASE WHEN EXCLUDED.error IS NULL THEN EXCLUDED.cooldown_ends"
            "   ELSE tool_releases.cooldown_ends END,"
            "  checked_at = now(), error = EXCLUDED.error",
            (tool, images, installed, latest, latest_at, cooldown_ends, (error or None) and error[:500]),
        )

    async def releases(self) -> list[dict]:
        return await self._all("SELECT * FROM tool_releases ORDER BY tool")

    # ---------- tester: runs and findings ----------

    async def table_counts(self) -> dict[str, int]:
        """Every table of the public schema with its row count (the restore test compares them)."""
        from city.tester.restore import COUNTS_SQL

        return {r["table_name"]: int(r["n"]) for r in await self._all(COUNTS_SQL)}


    async def test_start(self, kind: str, trigger: str) -> int:
        row = await self._one("INSERT INTO test_runs (kind, trigger) VALUES (%s, %s) RETURNING id",
                              (kind[:60], trigger[:200]))
        return row["id"]

    async def test_update(self, run_id: int, log: str, summary: dict | None = None) -> None:
        if summary is None:
            await self._exec("UPDATE test_runs SET log = %s WHERE id = %s", (log[-30000:], run_id))
        else:
            await self._exec("UPDATE test_runs SET log = %s, summary = %s WHERE id = %s",
                             (log[-30000:], Jsonb(summary), run_id))

    async def test_finish(self, run_id: int, result: str, summary: dict, log: str) -> None:
        await self._exec(
            "UPDATE test_runs SET finished_at = now(), result = %s, summary = %s, log = %s WHERE id = %s",
            (result, Jsonb(summary), log[-30000:], run_id),
        )

    async def test_run(self, run_id: int) -> dict | None:
        return await self._one("SELECT * FROM test_runs WHERE id = %s", (run_id,))

    async def test_runs(self, limit: int = 30, kind: str | None = None) -> list[dict]:
        if kind:
            return await self._all(
                "SELECT id, kind, trigger, started_at, finished_at, result, summary FROM test_runs"
                " WHERE kind = %s ORDER BY id DESC LIMIT %s", (kind, limit))
        return await self._all(
            "SELECT id, kind, trigger, started_at, finished_at, result, summary FROM test_runs"
            " ORDER BY id DESC LIMIT %s", (limit,))

    async def test_last(self) -> dict[str, dict]:
        """The last finished run of each kind: {kind: {id, finished_at, result, summary}}."""
        rows = await self._all(
            "SELECT DISTINCT ON (kind) id, kind, started_at, finished_at, result, summary FROM test_runs"
            " WHERE finished_at IS NOT NULL ORDER BY kind, id DESC")
        return {r["kind"]: r for r in rows}

    async def drill_history(self, per_drill: int = 2) -> dict[str, list[dict]]:
        """The last results of each crash drill (kind drill:<name>), newest first."""
        rows = await self._all(
            "SELECT * FROM (SELECT id, kind, finished_at, result, summary,"
            "  row_number() OVER (PARTITION BY kind ORDER BY id DESC) AS n"
            "  FROM test_runs WHERE kind LIKE 'drill:%%' AND finished_at IS NOT NULL) t"
            " WHERE n <= %s ORDER BY kind, id DESC", (per_drill,))
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["kind"].split(":", 1)[1], []).append(r)
        return out

    async def tests_interrupted(self) -> int:
        return await self._exec(
            "UPDATE test_runs SET finished_at = now(), result = 'failed',"
            " summary = coalesce(summary, '{}'::jsonb) || jsonb_build_object('interrupted', true),"
            " log = log || E'\\ninterrupted by a restart of the tester'"
            " WHERE finished_at IS NULL")

    async def findings_sync(self, source: str, items: list[dict], *, scope: list[str] | None = None) -> dict:
        """Store what one run of a source found: {key, severity, title, detail}.
        New keys are opened (or reopened), known ones refreshed; open findings of
        this source that the run no longer reports are resolved. With scope (key
        prefixes), only findings under those prefixes can be resolved: a run that
        checked part of a source leaves the rest alone. Returns
        {"new": [finding rows opened now], "resolved": n}."""
        new: list[dict] = []
        keys = [i["key"][:300] for i in items]
        async with self.pool.connection() as conn, conn.transaction():
            for i in items:
                cur = await conn.execute(
                    "INSERT INTO findings (source, key, severity, title, detail) VALUES (%s, %s, %s, %s, %s)"
                    " ON CONFLICT (source, key) DO UPDATE SET severity = EXCLUDED.severity,"
                    "  title = EXCLUDED.title, detail = EXCLUDED.detail, last_seen = now(),"
                    "  first_seen = CASE WHEN findings.status = 'resolved' THEN now() ELSE findings.first_seen END,"
                    "  reported_at = CASE WHEN findings.status = 'resolved' THEN NULL ELSE findings.reported_at END,"
                    "  resolved_at = NULL, status = 'open'"
                    " RETURNING *, (xmax = 0) AS inserted, (first_seen = last_seen) AS fresh",
                    (source, i["key"][:300], i["severity"], i["title"][:300], (i.get("detail") or "")[:4000]))
                row = await cur.fetchone()
                if row["inserted"] or row["fresh"]:
                    new.append(row)
            where = "source = %s AND status = 'open' AND NOT (key = ANY(%s))"
            args: list = [source, keys]
            if scope is not None:
                where += " AND key LIKE ANY(%s)"
                args.append([p.replace("%", r"\%").replace("_", r"\_") + "%" for p in scope])
            cur = await conn.execute(
                f"UPDATE findings SET status = 'resolved', resolved_at = now() WHERE {where}", args)
            resolved = cur.rowcount
        red = [row for row in new if str(row.get("severity", "")).lower() in ("critical", "high")]
        if red:
            from city.notify_push import push_all
            await push_all(self, "Security alert", str(red[0].get("title") or "A high severity finding was raised"),
                           "/city/security")
        return {"new": new, "resolved": resolved}

    async def findings_list(self, status: str = "open", limit: int = 200) -> list[dict]:
        return await self._all(
            "SELECT * FROM findings WHERE status = %s ORDER BY"
            " array_position(ARRAY['critical','high','medium','low','info'], severity), last_seen DESC LIMIT %s",
            (status, limit))

    async def findings_counts(self) -> dict[str, int]:
        rows = await self._all("SELECT severity, count(*) AS n FROM findings WHERE status = 'open' GROUP BY severity")
        return {r["severity"]: r["n"] for r in rows}

    async def findings_mark_reported(self, ids: list[int]) -> None:
        if ids:
            await self._exec("UPDATE findings SET reported_at = now() WHERE id = ANY(%s)", (ids,))

    async def findings_unreported(self, severities: tuple[str, ...] = ("critical", "high", "medium")) -> list[dict]:
        return await self._all(
            "SELECT * FROM findings WHERE status = 'open' AND reported_at IS NULL AND severity = ANY(%s)"
            " ORDER BY id", (list(severities),))

    # ---------- events ----------

    async def event(self, job_id: int | None, worker_id: int | None, kind: str, payload: dict) -> None:
        await self._exec(
            "INSERT INTO events (job_id, worker_id, kind, payload) VALUES (%s, %s, %s, %s)",
            (job_id, worker_id, kind, Jsonb(payload)),
        )

    async def events_for_job(self, job_id: int, limit: int = 100) -> list[dict]:
        return await self._all(
            "SELECT e.*, w.name AS worker_name FROM events e LEFT JOIN workers w ON w.id = e.worker_id"
            " WHERE e.job_id = %s ORDER BY e.id DESC LIMIT %s",
            (job_id, limit),
        )
