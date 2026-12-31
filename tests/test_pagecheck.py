"""Page check helpers and the tester's findings (no database)."""

from datetime import UTC, datetime, timedelta

from city.tester import health
from city.tester.run import TestRun
from city.web import pagecheck

NOW = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)


def test_fill_and_skip():
    values = {"job_id": "5", "project_id": "2", "patch_run": "9", "test_run": "11", "slug": "codex-free"}
    assert pagecheck.fill("/jobs/{job_id}/live", values) == "/jobs/5/live"
    assert pagecheck.fill("/security/runs/{run_id}", values) == "/security/runs/9"
    assert pagecheck.fill("/security/tests/{run_id}", values) == "/security/tests/11"
    assert pagecheck.fill("/services/{name}", values) == "/services/web"
    assert pagecheck.fill("/tasks/{task_id}", values) is None
    for path in ("/static/x.css", "/api/planner/jobs", "/preview/1/", "/planner/tty/ws", "/logout", "/health"):
        assert pagecheck.SKIP.search(path), path
    assert not pagecheck.SKIP.search("/security")


def test_page_findings():
    run = TestRun(None, "health", "test")
    assert health.page_findings(run, None, NOW) == 0 and not run.findings
    state = {"at": NOW.isoformat(), "checked": 20, "failures": [{"path": "/security", "status": 500}]}
    assert health.page_findings(run, state, NOW + timedelta(minutes=10)) == 1
    assert run.findings[-1].key == "page:/security" and run.findings[-1].severity == "high"
    run = TestRun(None, "health", "test")
    health.page_findings(run, {"at": NOW.isoformat(), "failures": []}, NOW + timedelta(hours=1))
    assert run.findings[-1].key == "pages:stale"
