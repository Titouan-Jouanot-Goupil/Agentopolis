"""Server-side sessions.

The cookie holds a random token. The database holds only an HMAC of it,
keyed with the session_key secret, so a database dump cannot be replayed.
A session ends after session_idle_hours without activity (a page that refreshes itself is
not activity), and after MAX_AGE in any case.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from city.store import Session, Store

COOKIE_NAME = "city_session"
MAX_AGE = timedelta(days=30)
TOUCH_EVERY = timedelta(minutes=1)      # one write a minute at most, whatever the number of requests


class SessionManager:
    def __init__(self, store: Store, session_key: str, idle: timedelta):
        if len(session_key) < 32:
            raise ValueError("session_key must be at least 32 characters")
        self.store = store
        self._key = session_key.encode()
        self.idle = idle

    def token_hash(self, token: str) -> bytes:
        return hmac.new(self._key, token.encode(), hashlib.sha256).digest()

    async def create(self, admin_id: int, now: datetime) -> str:
        await self.store.sessions_purge(now - self.idle)
        token = secrets.token_urlsafe(32)
        await self.store.session_create(self.token_hash(token), admin_id, secrets.token_urlsafe(32), now)
        return token

    def _over(self, session: Session, now: datetime) -> bool:
        return now - session.last_seen > self.idle or now - session.created_at > MAX_AGE

    async def load(self, token: str | None, now: datetime, active: bool = True) -> Session | None:
        """The live session for this cookie value; None if missing, idle too long or too old.
        active: a person did this (not a page refreshing itself): the idle time starts again."""
        if not token or len(token) > 128:
            return None
        th = self.token_hash(token)
        session = await self.store.session_get(th)
        if session is None:
            return None
        if self._over(session, now):
            await self.store.session_delete(th)
            return None
        if active and now - session.last_seen >= TOUCH_EVERY:
            await self.store.session_touch(th, now)
            session.last_seen = now
        return session

    async def alive(self, token: str | None, now: datetime) -> bool:
        """Like load, but does not count as activity (an open terminal nobody types in)."""
        if not token or len(token) > 128:
            return False
        session = await self.store.session_get(self.token_hash(token))
        return session is not None and not self._over(session, now)

    async def destroy(self, token: str | None) -> None:
        if token and len(token) <= 128:
            await self.store.session_delete(self.token_hash(token))
