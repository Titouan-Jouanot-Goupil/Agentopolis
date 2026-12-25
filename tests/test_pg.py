"""Integration tests against real PostgreSQL, in a throwaway schema.

They run when a database is reachable: inside the web container
(docker compose run --rm web pytest), or with CITY_TEST_DSN set.
"""

import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta

import pytest

from city.config import ConfigError, load_settings


def _dsn() -> str | None:
    if os.environ.get("CITY_TEST_DSN"):
        return os.environ["CITY_TEST_DSN"]
    try:
        return load_settings().dsn()
    except ConfigError:
        return None


DSN = _dsn()
pytestmark = pytest.mark.skipif(DSN is None, reason="no database (set CITY_TEST_DSN or run in the web container)")


async def _with_store(fn):
    import psycopg
    from psycopg.conninfo import make_conninfo

    from city.db import PgStore, make_pool, migrate

    schema = "test_" + secrets.token_hex(6)
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as admin:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        try:
            dsn = make_conninfo(DSN, options=f"-c search_path={schema}")
            async with await psycopg.AsyncConnection.connect(dsn) as conn:
                first = await migrate(conn)
                second = await migrate(conn)
            pool = make_pool(dsn)
            await pool.open(wait=True)
            async with pool.connection() as conn:   # pool connections use dict rows: must still work
                assert await migrate(conn) == []
            try:
                await fn(PgStore(pool), first, second)
            finally:
                await pool.close()
        finally:
            await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


def test_migrations_and_store():
    async def body(store, first, second):
        assert first == ["001_admins_sessions.sql", "002_projects_jobs_workers.sql",
                         "003_worker_tasks_paid_lock.sql", "004_planner.sql", "005_quotas_interruptions.sql",
                         "006_handoffs.sql", "007_security.sql", "008_tester.sql", "009_docker_pause.sql",
                         "010_city_map.sql", "011_autonomy.sql", "012_issues.sql",
                         "013_ideas.sql", "014_settings_overrides.sql",
                         "015_worker_quota_reset.sql", "016_issue_comments.sql",
                         "017_push_subscriptions.sql", "018_idea_topics.sql", "019_full_stop.sql", "020_pre_review.sql", "021_members.sql",
                         "022_layout_check.sql", "023_audit_runs.sql", "024_history.sql",
                         "025_member_workers.sql", "026_chat_files.sql"]
        assert second == []
        now = datetime.now(UTC)
        await store.ping()
        assert await store.admin_create("alice", "$argon2id$x", now)
        assert not await store.admin_create("alice", "$argon2id$y", now)
        alice = await store.admin_get("alice")
        assert alice.name == "alice"
        assert [a.name for a in await store.admin_list()] == ["alice"]

        await store.session_create(b"h1", alice.id, "c1", now)
        s = await store.session_get(b"h1")
        assert (s.admin_name, s.csrf) == ("alice", "c1")
        await store.session_touch(b"h1", now + timedelta(hours=1))
        await store.sessions_purge(now + timedelta(minutes=30))
        assert await store.session_get(b"h1") is not None
        assert await store.admin_set_password("alice", "$argon2id$z", now)
        assert await store.session_get(b"h1") is None   # reset closes sessions

        for _ in range(3):
            await store.attempt_log("alice", "192.0.2.1", "bad", now)
        await store.attempt_log("bob", "192.0.2.1", "bad", now)
        await store.attempt_log("alice", "192.0.2.9", "locked", now)
        assert await store.attempt_failures("alice", "192.0.2.1", now - timedelta(minutes=15)) == (3, 4)
        assert await store.attempt_failures("alice", "192.0.2.1", now + timedelta(seconds=1)) == (0, 0)

        assert await store.admin_delete("alice")
        assert not await store.admin_delete("alice")

    asyncio.run(_with_store(body))
