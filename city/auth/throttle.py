"""Login throttling: max_failures wrong passwords lock that account and that
IP address for lock_minutes. Every attempt is stored and logged."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from city.store import Store

log = logging.getLogger("city.auth")


class Throttle:
    def __init__(self, store: Store, max_failures: int = 5, lock: timedelta = timedelta(minutes=15)):
        self.store = store
        self.max_failures = max_failures
        self.lock = lock

    async def is_locked(self, name: str, ip: str, now: datetime) -> bool:
        by_name, by_ip = await self.store.attempt_failures(name, ip, now - self.lock)
        return by_name >= self.max_failures or by_ip >= self.max_failures

    async def record(self, name: str, ip: str, result: str, now: datetime) -> None:
        """result: "ok", "bad" or "locked". Only "bad" counts toward a lock."""
        await self.store.attempt_log(name, ip, result, now)
        if result == "ok":
            log.info("login ok name=%r ip=%s", name, ip)
        else:
            log.warning("login %s name=%r ip=%s", result, name, ip)
