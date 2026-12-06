"""Server-side sessions.

The cookie holds a random token. The database holds only an HMAC of it,
keyed with the session_key secret, so a database dump cannot be replayed.
A session ends after session_idle_hours without activity.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from city.store import Session, Store

COOKIE_NAME = "city_session"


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

    async def load(self, token: str | None, now: datetime) -> Session | None:
        """The live session for this cookie value, refreshed; None if missing or idle too long."""
        if not token or len(token) > 128:
            return None
        th = self.token_hash(token)
        session = await self.store.session_get(th)
        if session is None:
            return None
        if now - session.last_seen > self.idle:
            await self.store.session_delete(th)
            return None
        await self.store.session_touch(th, now)
        session.last_seen = now
        return session

    async def alive(self, token: str | None, now: datetime) -> bool:
        """Like load, but does not count as activity (an open terminal nobody types in)."""
        if not token or len(token) > 128:
            return False
        session = await self.store.session_get(self.token_hash(token))
        return session is not None and now - session.last_seen <= self.idle

    async def destroy(self, token: str | None) -> None:
        if token and len(token) <= 128:
            await self.store.session_delete(self.token_hash(token))
