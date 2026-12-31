"""Workers, their test and login tasks, their quota sleep, the paid lock and spend."""

from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

from city.records.base import Base


class WorkerRecords(Base):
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
