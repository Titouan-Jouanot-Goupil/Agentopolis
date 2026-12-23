"""The pool, the three ways to run a query, and the columns every list of jobs reads."""

from __future__ import annotations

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


class Base:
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

    async def notify(self, what: str = "") -> None:
        await self._exec("SELECT pg_notify(%s, %s)", (CHANNEL, what))
