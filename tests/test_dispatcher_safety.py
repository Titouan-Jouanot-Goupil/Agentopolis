"""What the 0.9.91 audit found in the dispatcher: a job runs once at a time, nothing waits
for the planner unseen, and one broken step never stops the others."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
import pytest

from city import audits
from city.dispatcher.quota import CHECK_FIRST, SOURCES, wake_time
from city.dispatcher.planner_runs import fit_issues, ready_since
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg, open_records

NOW = datetime(2026, 12, 23, 21, 0, tzinfo=UTC)


async def ready_job(records, tmp_path, n=1):
    pid = await records.project_create("p", str(tmp_path / "p"), None)
    await records.project_set_repo(pid, "ready", "main")
    await records.project_set_status(pid, "active")
    await records.workers_sync([{"slug": "w", "name": "W", "adapter": "drill", "image": "i", "config_file": "w.toml",
                                 "config": {}, "capabilities": ["code"], "max_running": 1, "cost_class": "free",
                                 "status": "idle", "last_error": None, "file_mtime": 1.0}])
    ids = await records.jobs_create(pid, [{"title": f"J{i}", "goal": "g", "done_criteria": "d", "capability": "code"}
                                          for i in range(n)])
    return (await records.workers_list())[0], ids


def pg(body):
    def run(pg_dsn, tmp_path):
        async def go():
            records, pool = await open_records(pg_dsn)
            try:
                await body(records, tmp_path)
            finally:
                await pool.close()
        asyncio.run(go())
    return needs_pg(run)


async def _once(records, tmp_path):
    worker, (jid,) = await ready_job(records, tmp_path)
    assert (await records.job_claim(worker["id"], ["code"]))["id"] == jid
    # Cancelled then tried again while its container still stops: it waits for that run's end.
    await records.job_cancel(jid)
    await records.job_retry(jid)
    assert await records.job_claim(worker["id"], ["code"], busy=[jid]) is None
    assert (await records.job_claim(worker["id"], ["code"], busy=[]))["id"] == jid
    # A long install outlives the lease: still not given to another worker.
    await records._exec("UPDATE jobs SET lease_expires_at = now() - interval '1 minute' WHERE id = %s", (jid,))
    assert await records.jobs_requeue_expired([jid]) == []
    assert await records.jobs_requeue_expired([]) == [jid]


async def _news(records, tmp_path):
    worker, (jid,) = await ready_job(records, tmp_path)
    old = NOW - timedelta(days=30)
    await records._exec("UPDATE jobs SET status = 'in_review', updated_at = %s WHERE id = %s", (old, jid))
    await records.preview_request(jid, "city")
    await records.preview_finish(jid, True, "log")
    assert (await records.job_get(jid))["updated_at"] > old            # the build check ended: news for the planner
    await records._exec("UPDATE jobs SET updated_at = %s WHERE id = %s", (old, jid))
    await records.job_pre_review_set(jid, {"status": "done", "verdict": "PASS"}, in_report=True)
    assert (await records.job_get(jid))["updated_at"] > old
    await records._exec("UPDATE jobs SET kind = 'idea' WHERE id = %s", (jid,))
    assert await records.jobs_awaiting_review() == []                   # ideas wait for the admin, not the planner


async def _sleeping(records, tmp_path):
    worker, _ = await ready_job(records, tmp_path)
    entry = {k: worker[k] for k in ("slug", "name", "adapter", "image", "config_file", "config", "capabilities",
                                    "max_running", "cost_class", "file_mtime")} | {"last_error": None}
    await records.worker_sleep(worker["id"], datetime.now(UTC) + timedelta(days=3), False, "quota")
    await records.worker_set_status(worker["id"], "idle")               # the end of its last run, a moment later
    assert (await records.worker_get(worker["id"]))["status"] == "sleeping"
    await records.workers_sync([entry | {"status": "disabled"}])
    assert (await records.worker_get(worker["id"]))["status"] == "disabled"
    await records.workers_sync([entry | {"status": "idle"}])
    assert (await records.worker_get(worker["id"]))["status"] == "sleeping"


async def _orphans(records, tmp_path):
    worker, (jid,) = await ready_job(records, tmp_path)
    pid = (await records.job_get(jid))["project_id"]
    first = await records.job_create(pid, f"Review #{jid}: J", "g", kind="review")
    second = await records.job_create(pid, f"Review #{jid}: J", "g", kind="review")
    await records._exec("UPDATE jobs SET created_at = now() - interval '1 hour'")
    await records._exec("UPDATE jobs SET status = 'in_review' WHERE id = %s", (jid,))
    await records.job_pre_review_set(jid, {"status": "pending", "review_job": second})
    assert await records.pre_reviews_orphaned() == [first]
    await records._exec("UPDATE jobs SET status = 'accepted' WHERE id = %s", (jid,))
    assert sorted(await records.pre_reviews_orphaned()) == [first, second]


async def _history(records, tmp_path):
    for days in (400, 300, 1):
        await records._exec("INSERT INTO test_runs (kind, started_at, finished_at, result) VALUES ('health',"
                            " now() - make_interval(days => %s), now() - make_interval(days => %s), 'ok')", (days, days))
    await records._exec("INSERT INTO test_runs (kind, started_at, finished_at, result) VALUES ('health',"
                        " now() - interval '200 days', now() - interval '200 days', 'failed')")
    assert (await records.history_prune())["test_runs"] == 2
    rows = await records._all("SELECT result FROM test_runs ORDER BY id")
    assert [r["result"] for r in rows] == ["ok", "failed"]              # the newest of each result stays


test_a_job_never_runs_twice_at_once = pg(_once)
test_the_end_of_a_check_is_news_for_the_planner = pg(_news)
test_a_worker_switched_off_and_on_still_waits_for_its_quota = pg(_sleeping)
test_review_jobs_nobody_waits_for_are_found = pg(_orphans)
test_old_history_goes_and_the_newest_of_each_stays = pg(_history)


def test_a_pre_review_that_never_comes_ends_as_news():
    job = {"updated_at": NOW, "pre_review": {"status": "pending", "filed": NOW.isoformat()}}
    assert ready_since(job) == NOW + timedelta(hours=6)
    assert ready_since({"updated_at": NOW, "pre_review": None}) == NOW


@pytest.mark.parametrize("statuses,seen", [([], None), (["done", "failed"], 0), (["failed", "done"], 1),
                                           (["failed", "failed", "done"], 0)])
def test_one_failed_review_run_is_not_a_look(statuses, seen):
    runs = [{"status": s, "started_at": NOW - timedelta(hours=i)} for i, s in enumerate(statuses)]

    async def ended():
        return runs
    d = SimpleNamespace(records=SimpleNamespace(reviews_ended=ended))
    assert asyncio.run(Dispatcher.reviewed_until(d)) == (None if seen is None else runs[seen]["started_at"])


def test_a_failing_step_never_stops_the_next_ones():
    done = []

    async def broken():
        raise RuntimeError("a bad row")

    async def fine():
        done.append(1)

    async def no_database():
        raise psycopg.OperationalError("gone")

    async def body():
        await Dispatcher.step(None, "broken", broken)
        await Dispatcher.step(None, "fine", fine)
        with pytest.raises(psycopg.OperationalError):
            await Dispatcher.step(None, "db", no_database)
    asyncio.run(body())
    assert done == [1]


def test_a_reset_far_away_is_checked_first():
    until, source = wake_time({"resets_at": (NOW + timedelta(days=20)).isoformat()}, {}, 0, NOW)
    assert until == NOW + timedelta(days=8) and source in CHECK_FIRST and source in SOURCES
    assert wake_time({"resets_at": (NOW + timedelta(days=5)).isoformat()}, {}, 0, NOW)[1] == "error"


def test_an_audit_that_hits_a_limit_tries_again_the_same_day():
    on = {"enabled": True}
    state = {"date": NOW.date().isoformat(), "tries": 1}
    state = audits.after_run(state, "limit", NOW + timedelta(hours=1), NOW)
    assert state["date"] == NOW.date().isoformat()                      # the audit-day worker keeps its day
    assert not audits.try_again(on, state, NOW + timedelta(minutes=50))
    assert audits.try_again(on, state, NOW + timedelta(minutes=61))
    assert not audits.try_again(on, state, NOW + timedelta(days=1))     # another day, another audit
    assert "again_at" not in audits.after_run({**state, "tries": audits.MAX_TRIES}, "failed", None, NOW)
    assert "again_at" not in audits.after_run(state, "done", None, NOW)


def test_long_issues_fit_in_one_environment_variable():
    issues = [{"number": n, "body": "é" * 60_000, "owner_comments": [{"body": "x" * 60_000}]} for n in range(5)]
    text = fit_issues(issues)
    assert len(text.encode()) < 128 * 1024 and [i["number"] for i in json.loads(text)] == [0, 1, 2, 3, 4]
    assert fit_issues([{"body": "short"}]) == '[{"body": "short"}]'


async def _outbox(records, tmp_path):
    from city import notify_push
    await notify_push.push_all(records, "Worker quota hit", "b", "/city/usage")
    await notify_push.push_all(records, "old", "b", "/city/")
    await records._exec("UPDATE push_queue SET created_at = now() - interval '2 hours' WHERE title = 'old'")
    assert await records.push_queue_waiting() == 2
    assert [m["title"] for m in await records.push_queue_take()] == ["Worker quota hit"]     # once, and never old news
    assert await records.push_queue_take() == []


test_a_service_without_internet_leaves_its_notifications_to_the_website = pg(_outbox)
