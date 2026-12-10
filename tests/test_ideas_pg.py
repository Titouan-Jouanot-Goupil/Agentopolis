"""Per-project idea preferences in PostgreSQL."""

import asyncio

import pytest

from .conftest import needs_pg, open_records

pytestmark = needs_pg


def test_idea_settings_defaults_and_update(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            project_id = await records.project_create("ideas", "/tmp/ideas", None)
            project = await records.project_get(project_id)
            assert (project["ideas_enabled"], project["ideas_time"], project["ideas_focus"]) == (False, "09:00", "both")
            await records.project_set_ideas(project_id, True, "14:30", "improve")
            project = await records.project_get(project_id)
            assert (project["ideas_enabled"], project["ideas_time"], project["ideas_focus"]) == (True, "14:30", "improve")
            job_id = await records.job_create(project_id, "Existing job", "Do work")
            assert (await records._one("SELECT kind FROM jobs WHERE id = %s", (job_id,)))["kind"] == "work"
        finally:
            await pool.close()

    asyncio.run(body())
