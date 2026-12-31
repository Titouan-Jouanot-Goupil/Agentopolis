"""Projects, jobs, workers, events and git tasks in PostgreSQL.

Shared by the website and the services. Rows come back as dicts.
A change the dispatcher must act on sends NOTIFY city_dispatch.

One class, Records, made of one part per subject (jobs.py, workers.py...): each part's
methods read `self`, so a query may use any other.
"""

from __future__ import annotations

from city.records.base import CHANNEL, LEASE_MINUTES
from city.records.city_state import StateRecords
from city.records.jobs import JobRecords
from city.records.planning import PlanningRecords
from city.records.projects import ProjectRecords
from city.records.security import SecurityRecords
from city.records.testing import TestingRecords
from city.records.workers import WorkerRecords

__all__ = ["CHANNEL", "LEASE_MINUTES", "Records"]


class Records(ProjectRecords, JobRecords, WorkerRecords, StateRecords, PlanningRecords, SecurityRecords, TestingRecords):
    """Every query of the city."""
