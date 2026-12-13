"""Per-project idea preferences in PostgreSQL."""

import asyncio

import pytest

from .conftest import needs_pg, open_records
from .test_phase4_pg import admin_session, city, ready_project  # noqa: F401  (fixture)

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


def test_project_page_saves_idea_settings_and_rejects_bad_values(city):
    project_id = ready_project(city, "ideas-ui")
    csrf = admin_session(city)
    page = city.get(f"/city/projects/{project_id}")
    assert page.status_code == 200 and 'name="time" type="time"' in page.text
    base = {"csrf": csrf, "enabled": "on", "time": "09:45", "focus": "new"}
    assert city.post(f"/city/projects/{project_id}/ideas", data=base).status_code == 303
    project = city.call(city.records.project_get, project_id)
    assert (project["ideas_enabled"], project["ideas_time"], project["ideas_focus"]) == (True, "09:45", "new")
    for bad in ({**base, "time": "24:00"}, {**base, "focus": "feature"}):
        response = city.post(f"/city/projects/{project_id}/ideas", data=bad)
        assert response.status_code == 303 and "error=" in response.headers["location"]
    project = city.call(city.records.project_get, project_id)
    assert (project["ideas_time"], project["ideas_focus"]) == ("09:45", "new")


def test_daily_idea_job_keeps_its_capability(pg_dsn):
    """idea_create_once once wrote 'cheap' whatever idea_job said, so every idea went
    to the local 3B model (the only worker with cheap)."""
    from datetime import UTC, datetime, timedelta

    from city.dispatcher.ideas import idea_job

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            project_id = await records.project_create("ideas-cap", "/tmp/ideas-cap", None)
            now = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
            start = now.replace(hour=0)
            fields = idea_job(await records.project_get(project_id), now, [], [])
            job_id = await records.idea_create_once(project_id, fields, start, start + timedelta(days=1))
            job = await records.job_get(job_id)
            assert (job["kind"], job["capability"]) == ("idea", "research")
        finally:
            await pool.close()

    asyncio.run(body())
