import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from city.config import Settings
from city.dispatcher.service import Dispatcher


class RankingRecords:
    def __init__(self, workers, jobs):
        self.workers = workers
        self.jobs = list(jobs)
        self.claims = []
        self.claim_calls = []

    async def city_paused(self):
        return None

    async def claims_paused(self):
        return None

    async def workers_list(self, include_removed=True):
        return self.workers

    async def job_claim(self, worker_id, capabilities, kinds=None, busy=None, rivals=None):
        if kinds:                       # members' questions: none here
            return None
        worker = next(w for w in self.workers if w["id"] == worker_id)
        self.claim_calls.append((worker["slug"], list(capabilities)))
        for index, job in enumerate(self.jobs):
            if job["capability"] in capabilities:
                self.claims.append((worker["slug"], job["capability"]))
                return self.jobs.pop(index)
        return None

    async def worker_set_status(self, worker_id, status, error=None):
        worker = next(w for w in self.workers if w["id"] == worker_id)
        worker["status"], worker["last_error"] = status, error


def worker(worker_id, slug, rank, capabilities, *, save_for=(), status="idle", max_running=1, enabled=True):
    return {
        "id": worker_id,
        "slug": slug,
        "status": status,
        "available_at": datetime.now(UTC) - timedelta(seconds=1),
        "capabilities": list(capabilities),
        "max_running": max_running,
        "cost_class": "free",
        "image": "worker:latest",
        "last_error": None,
        "config": {"rank": rank, "save_for": list(save_for), "enabled": enabled, "network": "egress"},
    }


def ready_job(job_id, capability):
    return {"id": job_id, "capability": capability, "project_id": 1}


async def run_tick(records):
    dispatcher = Dispatcher(Settings(max_running=8), records, object())

    async def no_image_problem(_image):
        return None

    async def no_run(_job, _worker):
        return None

    dispatcher.image_problem = no_image_problem
    dispatcher._run_job = no_run
    dispatcher.memory_ok = lambda: True
    await dispatcher.start_jobs()
    await asyncio.gather(*list(dispatcher.jobs.values()))


def test_ranked_workers_claim_ordinary_jobs_before_stronger_workers():
    records = RankingRecords(
        [
            worker(4, "strong", 90, ["hard"], save_for=["hard"]),
            worker(3, "zeta", 40, ["research"]),
            worker(2, "alpha", 40, ["code"]),
            worker(1, "weak", 10, ["cheap"]),
        ],
        [ready_job(1, "hard"), ready_job(2, "research"), ready_job(3, "code"), ready_job(4, "cheap")],
    )

    asyncio.run(run_tick(records))

    assert records.claims == [
        ("weak", "cheap"),
        ("alpha", "code"),
        ("zeta", "research"),
        ("strong", "hard"),
    ]


@pytest.mark.parametrize("weaker_status", ["idle", "working"])
def test_available_weaker_worker_defers_ordinary_jobs_but_saved_capability_runs(caplog, weaker_status):
    caplog.set_level("INFO", logger="city.dispatcher")
    records = RankingRecords(
        [worker(2, "strong", 90, ["code", "hard"], save_for=["hard"]),
         worker(1, "weak", 10, ["code"], status=weaker_status)],
        [ready_job(1, "code"), ready_job(2, "hard")],
    )

    asyncio.run(run_tick(records))

    assert records.claims == [("weak", "code"), ("strong", "hard")]
    assert records.claim_calls == [("weak", ["code"]), ("strong", ["hard"])]
    messages = [record.message for record in caplog.records
                if "workers saved ordinary capabilities" in record.message]
    assert len(messages) == 1 and "strong=code" in messages[0]


@pytest.mark.parametrize(
    "status,enabled,running,future",
    [("sleeping", True, False, False), ("disabled", False, False, False), ("locked", True, False, False),
     ("error", True, False, False), ("working", True, True, False),
     ("idle", True, False, True)],
)
def test_stronger_worker_takes_ordinary_jobs_when_weaker_worker_is_unavailable(status, enabled, running, future):
    records = RankingRecords(
        [worker(2, "strong", 90, ["code"], save_for=["hard"]),
         worker(1, "weak", 10, ["code"], status=status, enabled=enabled)],
        [ready_job(1, "code")],
    )
    if future:
        records.workers[1]["available_at"] = datetime.now(UTC) + timedelta(minutes=5)
    dispatcher = Dispatcher(Settings(max_running=8), records, object())
    if running:
        dispatcher.job_worker[99] = 1

    async def no_image_problem(_image):
        return None

    async def no_run(_job, _worker):
        return None

    dispatcher.image_problem = no_image_problem
    dispatcher._run_job = no_run
    dispatcher.memory_ok = lambda: True

    async def body():
        await dispatcher.start_jobs()
        await asyncio.gather(*list(dispatcher.jobs.values()))

    asyncio.run(body())

    assert records.claims == [("strong", "code")]
