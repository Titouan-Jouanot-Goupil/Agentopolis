"""Which worker may take which job, right now: pure decisions, no database and no Docker.

The dispatcher (service.py, start_jobs) builds a Picker from the workers' rows, asks each
worker in rank order what it may claim, and closes the ones that turn out unable to work (no
image, asleep, over their cap): a closed worker is not waited for."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import NamedTuple

from city.chat import CAPABILITY

RUNNABLE = ("idle", "working")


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
        audit days still answers members' questions outside them (rivals says which)."""
        worker = self.workers[index]
        if not audit_only(worker) or self.audit_open:
            return None
        return ["chat"] if CAPABILITY in self._allowed(worker) else []

    def rivals(self, index: int) -> list[str]:
        """The free workers a question is left to when the admins let one of them answer it: every
        other one for a worker outside its audit days, the weaker ones for the rest."""
        last = self.kinds(index) is not None
        return [w["slug"] for i, w in enumerate(self.workers)
                if CAPABILITY in self._open[i] and (i != index if last else i < index)]

    def offer(self, index: int) -> Offer:
        """What the worker may claim: all its capabilities, less the ordinary ones a weaker free
        worker has too. save_for lists the ones it never leaves to another."""
        if self.kinds(index) is not None:
            return Offer([], [])
        worker = self.workers[index]
        left = set().union(*self._open[:index]) - set(config(worker).get("save_for") or [])
        allowed = self._allowed(worker)
        return Offer([c for c in allowed if c not in left], [c for c in allowed if c in left])

    def questions_only(self, index: int) -> bool:
        """It takes no research job now, but may take a question its rivals may not answer."""
        return self.kinds(index) == ["chat"] or CAPABILITY in self.offer(index).deferred
