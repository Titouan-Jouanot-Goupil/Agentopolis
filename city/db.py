"""PostgreSQL: async connection pool, numbered SQL migrations, and PgStore."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from importlib import resources

from psycopg import AsyncConnection
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import AsyncConnectionPool

from city.store import Admin, Session

log = logging.getLogger("city.db")

_MIGRATION_RE = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")
_LOCK_ID = 0x0C17_0001  # advisory lock held while migrating


def migration_files() -> list[tuple[int, str, str]]:
    """[(number, filename, sql)] sorted by number. Numbers must be unique."""
    found = []
    for entry in resources.files("city.migrations").iterdir():
        m = _MIGRATION_RE.match(entry.name)
        if m:
            found.append((int(m.group(1)), entry.name, entry.read_text()))
    found.sort()
    numbers = [n for n, _, _ in found]
    if len(numbers) != len(set(numbers)):
        raise RuntimeError("two migrations share a number")
    return found


async def migrate(conn: AsyncConnection) -> list[str]:
    """Apply pending migrations, each in its own transaction. Returns the names applied."""
    applied: list[str] = []
    await conn.set_autocommit(True)
    await conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK_ID,))
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " number int PRIMARY KEY, name text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        async with conn.cursor(row_factory=tuple_row) as cur:  # pool connections default to dict rows
            await cur.execute("SELECT number FROM schema_migrations")
            done = {row[0] for row in await cur.fetchall()}
        for number, name, sql in migration_files():
            if number in done:
                continue
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (number, name) VALUES (%s, %s)", (number, name)
                )
            log.info("applied migration %s", name)
            applied.append(name)
    finally:
        await conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
    return applied


def make_pool(dsn: str, *, min_size: int = 1, max_size: int = 5, **kwargs) -> AsyncConnectionPool:
    # Each connection is checked before use: after the database restarts (a patch
    # run replacing db), the pool drops the dead ones instead of handing them out.
    kwargs.setdefault("check", AsyncConnectionPool.check_connection)
    return AsyncConnectionPool(
        dsn, min_size=min_size, max_size=max_size, open=False, kwargs={"row_factory": dict_row}, **kwargs
    )


class PgStore:
    def __init__(self, pool: AsyncConnectionPool):
        self.pool = pool

    async def ping(self) -> None:
        async with self.pool.connection(timeout=3) as conn:
            await conn.execute("SELECT 1")

    # admins

    async def admin_create(self, name: str, password_hash: str, now: datetime, role: str = "admin") -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO admins (name, password_hash, created_at, updated_at, role)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (name) DO NOTHING",
                (name, password_hash, now, now, role),
            )
            return cur.rowcount == 1

    async def admin_get(self, name: str) -> Admin | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, name, password_hash, created_at, role FROM admins WHERE name = %s", (name,)
            )
            row = await cur.fetchone()
            return Admin(**row) if row else None

    async def admin_list(self) -> list[Admin]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT id, name, password_hash, created_at, role FROM admins ORDER BY name")
            return [Admin(**row) for row in await cur.fetchall()]

    async def admin_set_password(self, name: str, password_hash: str, now: datetime) -> bool:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE admins SET password_hash = %s, updated_at = %s WHERE name = %s RETURNING id",
                (password_hash, now, name),
            )
            row = await cur.fetchone()
            if not row:
                return False
            await conn.execute("DELETE FROM sessions WHERE admin_id = %s", (row["id"],))
            return True

    async def admin_delete(self, name: str) -> bool:
        async with self.pool.connection() as conn:
            await conn.execute("DELETE FROM chat_messages WHERE admin_id IN (SELECT id FROM admins WHERE name = %s)",
                               (name,))
            cur = await conn.execute("DELETE FROM admins WHERE name = %s", (name,))
            return cur.rowcount == 1

    async def account_activity(self) -> dict[int, dict]:
        """{admin id: {"sessions": open sessions, "last_seen": newest activity}} for the Accounts page."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT admin_id, count(*) AS sessions, max(last_seen) AS last_seen"
                                     " FROM sessions GROUP BY admin_id")
            return {r["admin_id"]: {"sessions": r["sessions"], "last_seen": r["last_seen"]} for r in await cur.fetchall()}

    # sessions

    async def session_create(self, token_hash: bytes, admin_id: int, csrf: str, now: datetime) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO sessions (token_hash, admin_id, csrf, created_at, last_seen)"
                " VALUES (%s, %s, %s, %s, %s)",
                (token_hash, admin_id, csrf, now, now),
            )

    async def session_get(self, token_hash: bytes) -> Session | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT s.admin_id, a.name AS admin_name, s.csrf, s.created_at, s.last_seen, a.role"
                " FROM sessions s JOIN admins a ON a.id = s.admin_id WHERE s.token_hash = %s",
                (token_hash,),
            )
            row = await cur.fetchone()
            return Session(**row) if row else None

    async def session_touch(self, token_hash: bytes, now: datetime) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("UPDATE sessions SET last_seen = %s WHERE token_hash = %s", (now, token_hash))

    async def session_delete(self, token_hash: bytes) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))

    async def sessions_purge(self, idle_before: datetime) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("DELETE FROM sessions WHERE last_seen < %s", (idle_before,))

    # login attempts

    async def attempt_log(self, name: str, ip: str, result: str, now: datetime) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO login_attempts (at, name, ip, result) VALUES (%s, %s, %s, %s)",
                (now, name, ip, result),
            )

    async def attempt_failures(self, name: str, ip: str, since: datetime) -> tuple[int, int]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FILTER (WHERE name = %s) AS by_name,"
                "       count(*) FILTER (WHERE ip = %s)   AS by_ip"
                " FROM login_attempts WHERE result = 'bad' AND at >= %s AND (name = %s OR ip = %s)",
                (name, ip, since, name, ip),
            )
            row = await cur.fetchone()
            return row["by_name"], row["by_ip"]
