"""Jobs: created, claimed, leased, handed off, finished, reviewed."""

from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

from city.records.base import Base, INSERT_JOB, JOB_COLUMNS, JOB_FROM, LEASE_MINUTES, job_values


class JobRecords(Base):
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
            "SELECT id, title, status, project_id, created_at, updated_at FROM jobs"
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
                        kinds: list[str] | None = None, busy: list[int] | None = None,
                        rivals: list[str] | None = None) -> dict | None:
        """Claim the next ready job for this worker: highest priority, then oldest; its
        project active; its dependencies all accepted. SKIP LOCKED, so two claims at
        the same moment never get the same job. A job paused by a quota, a killed
        container or a restart keeps its attempt number, and comes back with
        resumed_from set to that reason. busy: jobs whose previous run has not ended yet
        (cancelled, then tried again within seconds): never two containers in one workspace.
        A question never goes to a worker the admins, or the person asking, left out. rivals:
        only questions that none of these workers (free, and before this one) may answer."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "WITH next AS ("
                "  SELECT j.id, j.pause_reason AS was_paused FROM jobs j JOIN projects p ON p.id = j.project_id"
                "  JOIN workers w ON w.id = %(w)s"
                "  LEFT JOIN admins a ON j.kind = 'chat' AND a.id = (j.pre_review->>'asker')::bigint"
                "  WHERE j.status IN ('ready', 'retry') AND p.status = 'active' AND p.repo_state = 'ready'"
                "    AND j.capability = ANY(%(caps)s) AND NOT (j.id = ANY(%(busy)s::bigint[]))"
                "    AND (%(kinds)s::text[] IS NULL OR (j.kind = ANY(%(kinds)s::text[])"
                "         AND coalesce(j.pre_review->>'drill', '') <> 'true'))"   # never the weekly chat drill
                "    AND NOT (w.slug = ANY(coalesce(a.chat_off || a.chat_skip, '{}')))"
                "    AND (%(rivals)s::text[] IS NULL OR %(rivals)s::text[] <@ coalesce(a.chat_off || a.chat_skip, '{}'))"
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
                 "busy": busy or [], "rivals": rivals},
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
