"""Fix jobs from failures (city/autofix.py) and worker pre-reviews (city/dispatcher/prereview.py)."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from city import autofix
from city.dispatcher import prereview
from city.tester.run import Finding

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)


class Records:
    def __init__(self):
        self.state, self.jobs, self.created, self.pre, self.accepted = {}, {}, [], {}, []

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value

    async def project_by_name(self, name):
        return {"id": 1, "name": name}

    async def job_get(self, job_id):
        return self.jobs.get(job_id)

    async def job_create(self, project_id, title, goal, context="", done_criteria="", capability="code",
                         depends_on=None, priority=0, kind="work"):
        job_id = 100 + len(self.created)
        self.created.append({"id": job_id, "title": title, "context": context, "capability": capability,
                             "kind": kind, "priority": priority})
        self.jobs[job_id] = {"id": job_id, "status": "ready"}
        return job_id

    # pre-review
    orphans = ()

    async def pre_reviews_orphaned(self):
        return list(self.orphans)

    async def job_cancel(self, job_id):
        self.jobs[job_id]["status"] = "cancelled"

    async def jobs_needing_pre_review(self):
        return self._need

    async def pre_reviews_done(self):
        return self._done

    async def job_diff_get(self, job_id):
        return {"diff": "diff --git a/city/x.py b/city/x.py\n+print(1)\n"}

    async def job_pre_review_set(self, job_id, value, in_report=False):
        self.pre[job_id] = (value, in_report)
        self.jobs.setdefault(job_id, {"id": job_id})["pre_review"] = value

    async def job_accept(self, job_id, by):
        self.accepted.append(job_id)


SETTINGS = type("S", (), {"city_self_project": "agentopolis-main"})()


def test_failed_runs_and_broken_pages_become_one_fix_job_each():
    records = Records()
    findings = [Finding("page:/security", "high", "Page /security fails (HTTP 500)", "detail"),
                Finding("port:25565", "high", "Port answers"), Finding("service:web", "medium", "web slow")]
    filed = asyncio.run(autofix.consider(records, SETTINGS, "health", "findings", {}, "log", findings))
    assert len(filed) == 1 and records.created[0]["title"] == "Fix: Page /security fails (HTTP 500)"
    assert "do NOT bump the version" in records.created[0]["context"]
    # Same problem again while its job is open: nothing new.
    assert asyncio.run(autofix.consider(records, SETTINGS, "health", "findings", {}, "log", findings)) == []
    # A failed run files one; an interrupted one does not.
    assert len(asyncio.run(autofix.consider(records, SETTINGS, "drills", "failed", {"error": "boom"}, "x", []))) == 1
    assert asyncio.run(autofix.consider(records, SETTINGS, "website", "failed", {}, "interrupted by a restart", [])) == []


def test_a_finished_fix_job_allows_a_new_one_after_the_cooldown():
    records = Records()
    problem = {"key": "test:drills", "title": "t", "goal": "g", "context": "c"}
    first = asyncio.run(autofix.file(records, SETTINGS, problem, NOW))
    records.jobs[first]["status"] = "accepted"
    assert asyncio.run(autofix.file(records, SETTINGS, problem, NOW + timedelta(days=1))) is None
    assert asyncio.run(autofix.file(records, SETTINGS, problem, NOW + timedelta(days=8))) is not None
    assert asyncio.run(autofix.file(records, type("S", (), {"city_self_project": ""})(), problem, NOW)) is None


def test_pre_review_files_a_review_job_and_collects_its_verdict():
    records = Records()
    job = {"id": 7, "project_id": 1, "project_name": "p", "title": "Add X", "goal": "Do X", "done_criteria": "X works",
           "context": "", "report": {"summary": "did X", "tests": "12 passed"}, "worker_name": "Codex",
           "build_status": "ready"}
    records._need, records._done = [job], []
    asyncio.run(prereview.step(records, logging.getLogger("t")))
    review = records.created[0]
    assert review["kind"] == "review" and review["capability"] == "research" and review["title"] == "Review #7: Add X"
    assert "city/x.py" in review["context"] and "12 passed" in review["context"] and "X works" in review["context"]
    assert records.pre[7][0]["status"] == "pending"
    records._need = []
    records._done = [{"id": review["id"], "title": review["title"], "status": "in_review", "worker_slug": "copilot",
                      "report": {"summary": "Verdict: FAIL\nCriteria: X works: not met"}}]
    asyncio.run(prereview.step(records, logging.getLogger("t")))
    value, in_report = records.pre[7]
    assert value["verdict"] == "FAIL" and in_report and records.accepted == [review["id"]]
    # Tried again since, with a newer review job: the old verdict does not land on it.
    records.jobs[7]["pre_review"] = {"status": "pending", "review_job": 999}
    records._done[0]["id"] = review["id"]
    records.orphans, records.jobs[555] = [555], {"id": 555, "status": "ready"}
    asyncio.run(prereview.step(records, logging.getLogger("t")))
    assert records.jobs[7]["pre_review"]["review_job"] == 999 and records.jobs[555]["status"] == "cancelled"
    assert prereview.verdict({"id": 1, "status": "failed", "report": {}})["status"] == "none"
    assert prereview.verdict({"id": 1, "status": "in_review", "report": {"summary": "**Verdict:** pass"}})["verdict"] == "PASS"
