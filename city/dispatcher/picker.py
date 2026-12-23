"""Which worker may take which job, right now: pure decisions, no database and no Docker.

The dispatcher (service.py, start_jobs) builds a Picker from the workers' rows, asks each
worker in rank order what it may claim, and closes the ones that turn out unable to work (no
image, asleep, over their cap): a closed worker is not waited for."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import NamedTuple

RUNNABLE = ("idle", "working")
CHAT_CAPABILITY = "research"        # what a member's question asks for (city.records: chat jobs)


def config(worker: dict) -> dict:
    return worker.get("config") or {}


def ranked(workers: list[dict]) -> list[dict]:
    """The weakest worker first: ordinary jobs should use up its allowance, not a stronger one's."""
    return sorted(workers, key=lambda w: (config(w).get("rank", 50), w["slug"]))


def audit_only(worker: dict) -> bool:
    return config(worker).get("only_during") == "audit"


def awake(worker: dict, now: datetime) -> bool:
    return worker["status"] in RUNNABLE and worker["available_at"] <= now


class Offer(NamedTuple):
    capabilities: list[str]         # what it may claim now
    deferred: list[str]             # what it leaves to a weaker worker that is free


class Picker:
    def __init__(self, workers: list[dict], running_for: Callable[[int], int], now: datetime, *,
                 only: set[str] | None = None, audit_open: bool = False):
        """only: the capabilities that may start at all (the tester's drills), None for every one."""
        self.workers = ranked(workers)
        self.only = only
        self.audit_open = audit_open
        self._open = [self._free_capabilities(w, running_for(w["id"]), now) for w in self.workers]

    def _allowed(self, worker: dict) -> list[str]:
        return [c for c in worker.get("capabilities") or [] if self.only is None or c in self.only]

    def _free_capabilities(self, worker: dict, running: int, now: datetime) -> set[str]:
        free = config(worker).get("enabled") is True and awake(worker, now) and worker["max_running"] > running
        return set(self._allowed(worker)) if free else set()

    def close(self, index: int) -> None:
        """This worker takes nothing now: the stronger ones no longer leave it any job."""
        self._open[index].clear()

    def kinds(self, index: int) -> list[str] | None:
        """The job kinds this worker may take: None for all, [] for none. A worker kept for the
        audit days still answers members' chat questions outside them, but only while no other
        worker could (all asleep, busy or off)."""
        worker = self.workers[index]
        if not audit_only(worker) or self.audit_open:
            return None
        others = set().union(*(c for i, c in enumerate(self._open) if i != index))
        if CHAT_CAPABILITY in others or CHAT_CAPABILITY not in (worker.get("capabilities") or []):
            return []
        return ["chat"]

    def offer(self, index: int, kinds: list[str] | None = None) -> Offer:
        """What the worker may claim: all its capabilities, less the ordinary ones a weaker free
        worker has too. save_for lists the ones it never leaves to another."""
        worker = self.workers[index]
        weaker = set().union(*self._open[:index]) if not kinds else set()
        left = weaker - set(config(worker).get("save_for") or [])
        allowed = self._allowed(worker)
        return Offer([c for c in allowed if c not in left], [c for c in allowed if c in left])
