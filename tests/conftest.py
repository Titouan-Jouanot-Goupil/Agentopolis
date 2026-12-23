from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from city.config import Settings
from city.store import Admin, Session
from city.web.app import create_app

SESSION_KEY = "k" * 48


class MemoryStore:
    """In-memory Store for tests; mirrors PgStore's behaviour."""

    def __init__(self):
        self.admins: dict[str, Admin] = {}
        self.sessions: dict[bytes, dict] = {}
        self.attempts: list[tuple[datetime, str, str, str]] = []
        self._ids = itertools.count(1)
        self.down = False

    async def ping(self):
        if self.down:
            raise ConnectionError("db down")

    async def admin_create(self, name, password_hash, now, role="admin"):
        if name in self.admins:
            return False
        self.admins[name] = Admin(next(self._ids), name, password_hash, now, role)
        return True

    async def admin_get(self, name):
        return self.admins.get(name)

    async def admin_list(self):
        return sorted(self.admins.values(), key=lambda a: a.name)

    async def admin_set_password(self, name, password_hash, now):
        a = self.admins.get(name)
        if not a:
            return False
        self.admins[name] = replace(a, password_hash=password_hash)
        self.sessions = {k: v for k, v in self.sessions.items() if v["admin_id"] != a.id}
        return True

    async def admin_delete(self, name):
        a = self.admins.pop(name, None)
        if a:
            self.sessions = {k: v for k, v in self.sessions.items() if v["admin_id"] != a.id}
        return a is not None

    async def account_activity(self):
        out = {}
        for s in self.sessions.values():
            a = out.setdefault(s["admin_id"], {"sessions": 0, "last_seen": s["last_seen"]})
            a["sessions"] += 1
            a["last_seen"] = max(a["last_seen"], s["last_seen"])
        return out

    async def session_create(self, token_hash, admin_id, csrf, now):
        self.sessions[token_hash] = dict(admin_id=admin_id, csrf=csrf, created_at=now, last_seen=now)

    async def session_get(self, token_hash):
        s = self.sessions.get(token_hash)
        if not s:
            return None
        a = next(a for a in self.admins.values() if a.id == s["admin_id"])
        return Session(admin_name=a.name, role=a.role, **s)

    async def session_touch(self, token_hash, now):
        if token_hash in self.sessions:
            self.sessions[token_hash]["last_seen"] = now

    async def session_delete(self, token_hash):
        self.sessions.pop(token_hash, None)

    async def sessions_purge(self, idle_before):
        self.sessions = {k: v for k, v in self.sessions.items() if v["last_seen"] >= idle_before}

    async def attempt_log(self, name, ip, result, now):
        self.attempts.append((now, name, ip, result))

    async def attempt_failures(self, name, ip, since):
        bad = [a for a in self.attempts if a[3] == "bad" and a[0] >= since]
        return sum(a[1] == name for a in bad), sum(a[2] == ip for a in bad)


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


@pytest.fixture(autouse=True)
def _never_the_live_city(tmp_path_factory, monkeypatch):
    """No test touches the live city's folders under /srv/city: the security
    service's paths are computed at import, so each test gets its own."""
    from city.security import backup, compose, patch, report, scan
    from city.tester import attack, drills, health, review, run, service

    root = tmp_path_factory.mktemp("city")
    for module, name, path in ((compose, "WORKDIR", root / "security"), (patch, "WORKDIR", root / "security"),
                               (patch, "SELF_UPDATE_FILE", root / "security" / "self-update.json"),
                               (scan, "VM_DIR", root / "security" / "vm"), (backup, "BACKUPS", root / "backups"),
                               (report, "REQUESTS", root / "status" / "requests"),
                               (run, "WORKDIR", root / "tester"), (attack, "WORKDIR", root / "tester"),
                               (review, "WORKDIR", root / "tester"), (health, "STATUS", root / "status"),
                               (drills, "DRILL_VOLUME", root / "drill-volume"),
                               (drills, "FILL", root / "drill-volume" / "fill"),
                               (service, "STATUS_REPORTS", root / "status" / "reports")):
        monkeypatch.setattr(module, name, path)
    monkeypatch.setattr(health, "DISK_PATHS", {"disk": str(root), "drill volume": str(root / "drill-volume")})


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def settings():
    return Settings()


@pytest.fixture
def client(store, clock, settings):
    app = create_app(settings, store, SESSION_KEY, clock=clock)
    # https: the session cookie is Secure, so the client only sends it over https.
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        yield c


# ---- PostgreSQL in a throwaway schema (phase 2 tests) ----

def _test_dsn() -> str | None:
    import os

    from city.config import ConfigError, load_settings

    if os.environ.get("CITY_TEST_DSN"):
        return os.environ["CITY_TEST_DSN"]
    try:
        return load_settings().dsn()
    except ConfigError:
        return None


TEST_DSN = _test_dsn()
if TEST_DSN is None and __import__("os").environ.get("CITY_REQUIRE_PG"):      # set by ops/ship.py and the patch run
    raise RuntimeError("no database: a seventh of the suite would be skipped and still count as a success")
needs_pg = pytest.mark.skipif(TEST_DSN is None, reason="no database (set CITY_TEST_DSN or run in the web container)")


@pytest.fixture
def pg_dsn():
    """A DSN whose search_path is a fresh schema, dropped afterwards."""
    import secrets

    import psycopg
    from psycopg.conninfo import make_conninfo

    if TEST_DSN is None:
        pytest.skip("no database")
    schema = "test_" + secrets.token_hex(6)
    with psycopg.connect(TEST_DSN, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
    try:
        yield make_conninfo(TEST_DSN, options=f"-c search_path={schema}")
    finally:
        with psycopg.connect(TEST_DSN, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA "{schema}" CASCADE')


async def open_records(dsn):
    from city.db import make_pool, migrate
    from city.records import Records

    pool = make_pool(dsn, min_size=1, max_size=6)
    await pool.open(wait=True)
    async with pool.connection() as conn:
        await migrate(conn)
    return Records(pool), pool
