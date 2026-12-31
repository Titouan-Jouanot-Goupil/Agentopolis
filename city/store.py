"""What the web app and the CLI need from storage.

PgStore (city/db.py) is the real implementation. Tests use an in-memory one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass
class Admin:
    id: int
    name: str
    password_hash: str
    created_at: datetime
    role: str = "admin"                  # "admin", or "member": a member only chats (city/web/routes/chat.py)


@dataclass
class Session:
    admin_id: int
    admin_name: str
    csrf: str
    created_at: datetime
    last_seen: datetime
    role: str = "admin"


class Store(Protocol):
    async def ping(self) -> None: ...

    # admins
    async def admin_create(self, name: str, password_hash: str, now: datetime, role: str = "admin") -> bool: ...
    async def admin_get(self, name: str) -> Admin | None: ...
    async def admin_list(self) -> list[Admin]: ...
    async def admin_set_password(self, name: str, password_hash: str, now: datetime) -> bool: ...
    async def admin_delete(self, name: str) -> bool: ...
    async def account_activity(self) -> dict[int, dict]: ...

    # sessions (keyed by a hash of the cookie value, never the value itself)
    async def session_create(self, token_hash: bytes, admin_id: int, csrf: str, now: datetime) -> None: ...
    async def session_get(self, token_hash: bytes) -> Session | None: ...
    async def session_touch(self, token_hash: bytes, now: datetime) -> None: ...
    async def session_delete(self, token_hash: bytes) -> None: ...
    async def sessions_purge(self, idle_before: datetime) -> None: ...

    # login attempts: result is "ok", "bad" or "locked"
    async def attempt_log(self, name: str, ip: str, result: str, now: datetime) -> None: ...
    async def attempt_failures(self, name: str, ip: str, since: datetime) -> tuple[int, int]: ...
