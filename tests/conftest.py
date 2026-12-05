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

    async def admin_create(self, name, password_hash, now):
        if name in self.admins:
            return False
        self.admins[name] = Admin(next(self._ids), name, password_hash, now)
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

    async def session_create(self, token_hash, admin_id, csrf, now):
        self.sessions[token_hash] = dict(admin_id=admin_id, csrf=csrf, created_at=now, last_seen=now)

    async def session_get(self, token_hash):
        s = self.sessions.get(token_hash)
        if not s:
            return None
        name = next(a.name for a in self.admins.values() if a.id == s["admin_id"])
        return Session(admin_name=name, **s)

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
