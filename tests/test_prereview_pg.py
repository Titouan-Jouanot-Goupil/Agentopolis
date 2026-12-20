"""Worker pre-review and the automatic review, against PostgreSQL."""

import asyncio

from .conftest import needs_pg, open_records


@needs_pg
def test_pre_review_holds_the_automatic_review(pg_dsn):
    """A job whose worker pre-review is pending waits (6 hours at most); review jobs never go to the planner."""


    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            pid = await records.project_create("prereview", "/tmp/prereview", None)
            await records.project_set_repo(pid, "ready", "main")
            job = await records.job_create(pid, "Add X", "Do X", done_criteria="X")
            review = await records.job_create(pid, "Review #1: Add X", "check", kind="review")
            async with pool.connection() as conn:
                await conn.execute("UPDATE jobs SET status = 'in_review' WHERE id = ANY(%s)", ([job, review],))
            ids = {j["id"] for j in await records.jobs_awaiting_review()}
            assert job in ids and review not in ids
            await records.job_pre_review_set(job, {"status": "pending", "filed": "2999-01-01T00:00:00+00:00"})
            assert job not in {j["id"] for j in await records.jobs_awaiting_review()}
            await records.job_pre_review_set(job, {"status": "done", "verdict": "PASS"}, in_report=True)
            assert job in {j["id"] for j in await records.jobs_awaiting_review()}
            assert (await records.job_get(job))["report"]["pre_review"]["verdict"] == "PASS"
        finally:
            await pool.close()

    asyncio.run(body())
