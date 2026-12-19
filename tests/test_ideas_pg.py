"""Per-project idea preferences in PostgreSQL."""

import asyncio

from urllib.parse import unquote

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
            assert (project["ideas_topics"], project["ideas_per_day"], project["ideas_next_topic"]) == ([], 1, 0)
            await records.project_set_ideas(project_id, True, "14:30", "improve", ["Design", "Accessibility"], 3)
            project = await records.project_get(project_id)
            assert (project["ideas_enabled"], project["ideas_time"], project["ideas_focus"]) == (True, "14:30", "improve")
            assert (project["ideas_topics"], project["ideas_per_day"]) == (["Design", "Accessibility"], 3)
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
    assert 'name="topics"' in page.text and 'name="ideas_per_day"' in page.text
    base = {"csrf": csrf, "enabled": "on", "time": "09:45", "focus": "new",
            "topics": "Design\nAccessibility", "ideas_per_day": "3"}
    assert city.post(f"/city/projects/{project_id}/ideas", data=base).status_code == 303
    project = city.call(city.records.project_get, project_id)
    assert (project["ideas_enabled"], project["ideas_time"], project["ideas_focus"]) == (True, "09:45", "new")
    assert (project["ideas_topics"], project["ideas_per_day"]) == (["Design", "Accessibility"], 3)
    assert city.get(f"/city/projects/{project_id}").status_code == 200
    escaped = {**base, "topics": "<script>alert(1)</script>"}
    assert city.post(f"/city/projects/{project_id}/ideas", data=escaped).status_code == 303
    page = city.get(f"/city/projects/{project_id}")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text and "<script>alert(1)</script>" not in page.text
    for bad, message in (
        ({**base, "time": "24:00"}, "valid HH:MM"),
        ({**base, "focus": "feature"}, "focus must"),
        ({**base, "ideas_per_day": "0"}, "between 1 and 5"),
        ({**base, "ideas_per_day": "6"}, "between 1 and 5"),
        ({**base, "topics": "\n".join(f"Topic {n}" for n in range(11))}, "no more than 10 topics"),
        ({**base, "topics": "x" * 201}, "at most 200 characters"),
    ):
        response = city.post(f"/city/projects/{project_id}/ideas", data=bad)
        assert response.status_code == 303 and message in unquote(response.headers["location"])
    project = city.call(city.records.project_get, project_id)
    assert (project["ideas_time"], project["ideas_focus"], project["ideas_per_day"]) == ("09:45", "new", 3)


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
            fields = [idea_job(await records.project_get(project_id), now, [], [])]
            job_id = await records.idea_create_once(project_id, fields, start, start + timedelta(days=1))
            job = await records.job_get(job_id)
            assert (job["kind"], job["capability"]) == ("idea", "research")
        finally:
            await pool.close()

    asyncio.run(body())


def test_topic_rotation_across_days_and_with_more_ideas_than_topics(pg_dsn):
    from datetime import UTC, datetime, timedelta

    from city.dispatcher.ideas import idea_job

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            project_id = await records.project_create("ideas-rotate", "/tmp/ideas-rotate", None)
            topics = ["Design", "Accessibility"]
            await records.project_set_ideas(project_id, True, "09:00", "both", topics, 1)
            day = datetime(2026, 12, 1, tzinfo=UTC)
            today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            observed = []
            for offset in range(4):
                now = day + timedelta(days=offset, hours=9)
                project = await records.project_get(project_id)
                fields = []
                for topic in topics:
                    previous, opened = await records.idea_context(project_id, topic)
                    if topic == "Design" and offset == 2:
                        assert "Idea: 2026-12-01: Design" in previous
                    fields.append(idea_job(project, now, previous, opened, topic))
                # The database stamps created_at with the real time: count in today's real window,
                # then age the rows by a day so the next simulated day starts empty.
                job_id = await records.idea_create_once(
                    project_id, fields, today, today + timedelta(days=1), rotate_topics=True
                )
                observed.append((await records.job_get(job_id))["title"])
                await records._exec("UPDATE jobs SET created_at = created_at - interval '1 day'"
                                    " WHERE project_id = %s", (project_id,))
            assert observed == [
                "Idea: 2026-12-01: Design",
                "Idea: 2026-12-02: Accessibility",
                "Idea: 2026-12-03: Design",
                "Idea: 2026-12-04: Accessibility",
            ]
            for number in range(31):
                await records.job_create(project_id, f"Unrelated idea {number}", "An unrelated topic", kind="idea")
            previous, _ = await records.idea_context(project_id, "Design")
            assert "Idea: 2026-12-01: Design" in previous

            project_id = await records.project_create("ideas-many", "/tmp/ideas-many", None)
            await records.project_set_ideas(project_id, True, "09:00", "both", topics, 5)
            now = datetime(2026, 12, 5, 9, tzinfo=UTC)
            project = await records.project_get(project_id)
            for _ in range(5):
                fields = []
                for topic in topics:
                    previous, opened = await records.idea_context(project_id, topic)
                    fields.append(idea_job(project, now, previous, opened, topic))
                start = today
                job_id = await records.idea_create_once(
                    project_id, fields, start, start + timedelta(days=1), rotate_topics=True
                )
                assert job_id is not None
            assert await records.idea_create_once(
                project_id, fields, start, start + timedelta(days=1), rotate_topics=True
            ) is None
            jobs = await records._all(
                "SELECT title FROM jobs WHERE project_id = %s AND kind = 'idea' ORDER BY id", (project_id,)
            )
            assert [job["title"] for job in jobs] == [
                "Idea: 2026-12-05: Design",
                "Idea: 2026-12-05: Accessibility",
                "Idea: 2026-12-05: Design",
                "Idea: 2026-12-05: Accessibility",
                "Idea: 2026-12-05: Design",
            ]
        finally:
            await pool.close()

    asyncio.run(body())


def test_multiple_untargeted_ideas_keep_the_existing_focus_and_count_is_race_safe(pg_dsn):
    from datetime import UTC, datetime, timedelta

    from city.dispatcher.ideas import idea_job

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            project_id = await records.project_create("ideas-untargeted", "/tmp/ideas-untargeted", None)
            await records.project_set_ideas(project_id, True, "09:00", "improve", [], 3)
            now = datetime(2026, 12, 8, 9, tzinfo=UTC)
            start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)   # created_at is real time
            fields = [idea_job(await records.project_get(project_id), now, [], [])]
            results = await asyncio.gather(*(
                records.idea_create_once(project_id, fields, start, start + timedelta(days=1))
                for _ in range(8)
            ))
            assert sum(job_id is not None for job_id in results) == 3
            jobs = await records._all(
                "SELECT title, goal, capability, kind FROM jobs WHERE project_id = %s AND kind = 'idea'",
                (project_id,),
            )
            assert len(jobs) == 3
            assert {job["title"] for job in jobs} == {"Idea: 2026-12-08"}
            assert all("focus: improve" in job["goal"] and job["capability"] == "research"
                       and job["kind"] == "idea" for job in jobs)
            project = await records.project_get(project_id)
            assert project["ideas_next_topic"] == 0
        finally:
            await pool.close()

    asyncio.run(body())


def test_ideas_open_count_counts_unfinished_ideas_only(pg_dsn):
    from datetime import UTC, datetime, timedelta

    from city.dispatcher.ideas import idea_job

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            before = await records.ideas_open_count()
            project_id = await records.project_create("ideas-open", "/tmp/ideas-open", None)
            now = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
            start = now.replace(hour=0)
            fields = [idea_job(await records.project_get(project_id), now, [], [])]
            job_id = await records.idea_create_once(project_id, fields, start, start + timedelta(days=1))
            assert await records.ideas_open_count() == before + 1
            await records.job_cancel(job_id)
            assert await records.ideas_open_count() == before
        finally:
            await pool.close()

    asyncio.run(body())
