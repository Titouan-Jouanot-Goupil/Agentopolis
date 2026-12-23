"""ops/ship.py, the morning summary and the For admins clean-up (no database)."""

import asyncio
import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from city.security import summary
from city.tester import admin_items
from city.web.admin_notes import blocks, hide_done

OPS = Path(__file__).resolve().parent.parent / "ops"
needs_ops = pytest.mark.skipif(not (OPS / "ship.py").exists(), reason="ops/ is not in this image")
NOW = datetime(2026, 12, 21, 9, 45, tzinfo=UTC)


def ship():
    spec = importlib.util.spec_from_file_location("ship_under_test", OPS / "ship.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@needs_ops
def test_ship_reads_pytest_and_patch_output_and_waits_for_the_helper():
    s = ship()
    assert s.suite_summary("....\n===== 640 passed, 109 skipped in 80.1s =====\n") == "640 passed, 109 skipped in 80.1s"
    assert s.patch_result("...\npatch: done\npatch run #93: ok\n") == (93, "ok")
    assert s.patch_result("nothing") == (None, "unknown")
    healthy = "\n".join(json.dumps({"Service": n, "State": "running", "Health": "healthy"}) for n in ("web", "db"))
    assert s.busy(healthy, "city-web-1 city-db-1") is None
    assert "replacing itself" in s.busy(healthy, "city-web-1 city-security-update-91")
    starting = json.dumps({"Service": "security", "State": "running", "Health": "starting"})
    assert "starting" in s.busy(starting, "")
    assert s.main(["city-planner", "city-app"]) == 2           # the planner image must come last
    assert s.main(["not-an-image"]) == 2


def build(**over):
    args = dict(nightly={"date": "2026-12-21", "finished": "2026-12-21T04:33:00+00:00"},
                self_deploy={"at": "2026-12-21T04:32:00+00:00", "result": "ok", "deployed": "abcdef1234"},
                self_publish={}, self_project="agentopolis-main",
                patch_runs=[{"id": 9, "result": "ok", "started_at": NOW - timedelta(hours=6)}],
                backups=[{"at": NOW - timedelta(hours=6), "result": "ok"}],
                tests=[{"kind": "health", "result": "ok", "started_at": NOW - timedelta(hours=1),
                        "finished_at": NOW - timedelta(hours=1)}],
                findings={"medium": 3}, disk_pct=60.0)
    args.update(over)
    return summary.build(NOW, **args)


def test_morning_summary_all_good_and_problems():
    good = build()
    assert good["ok"] and good["problems"] == [] and any("Self-deploy: ok" in line for line in good["lines"])
    assert summary.push_text(good)[0] == "Last night: all good"
    bad = build(nightly={"date": "2026-12-20"}, backups=[], findings={"high": 2}, disk_pct=91.0,
                self_publish={"error": "remote: Changes must be made through a pull request."},
                tests=[{"kind": "drills", "result": "failed", "started_at": NOW - timedelta(hours=2),
                        "finished_at": NOW - timedelta(hours=2)}])
    text = " ".join(bad["problems"])
    for part in ("nightly run did not finish", "No good backup", "2 high", "Disk 91%", "pull request", "drills"):
        assert part in text, part
    assert summary.push_text(bad)[0] == "Last night: 6 problems"


def test_morning_summary_is_due_once_a_day_after_its_time():
    assert not summary.due(NOW.replace(hour=9, minute=0), None)
    assert summary.due(NOW, None)
    assert not summary.due(NOW, {"date": "2026-12-21"})


class Records:
    def __init__(self, section):
        self.state = {"admin_notes": {"section": section}}

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value


SECTION = """**Close issue #22**
It is done: https://github.com/o/r/issues/22

**Merge PR #81**
1. Open https://github.com/o/r/pull/81

**Install the timer**
1. Run it:
   ```
   ./ops/status.py install-user-units
   ```
"""


def test_for_admins_items_with_closed_github_refs_are_hidden():
    assert admin_items.refs("see https://github.com/o/r/pull/81 and issue #5", "o/r") == ["o/r#5", "o/r#81"]

    def handler(request):
        number = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json={"state": "closed" if number == "22" else "open"})

    records = Records(SECTION)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await admin_items.check(records, type("S", (), {"issues_repo": ""})(), NOW, client)
    state = asyncio.run(run())
    assert state["refs"] == ["o/r#22", "o/r#81"] and state["done"] == ["o/r#22"]
    assert asyncio.run(admin_items.check(records, None, NOW + timedelta(minutes=5))) is None   # not due yet
    shown, hidden = hide_done(blocks(SECTION), state["done"])
    titles = [b["parts"][0]["text"] for b in shown if b["type"] == "title"]
    assert hidden == 1 and titles == ["Merge PR #81", "Install the timer"]


def test_publish_takes_the_newest_live_commit():
    from city.dispatcher.planner_runs import publish_candidate

    live = {"commit": "b" * 40, "at": "2026-12-20T22:06:00+00:00", "run": 98}
    deploy = {"deployed": "a" * 40, "at": "2026-12-19T04:32:00+00:00", "result": "ok"}
    assert publish_candidate(live, deploy) == ("b" * 40, "2026-12-20T22:06:00+00:00")
    assert publish_candidate(None, deploy) == ("a" * 40, "2026-12-19T04:32:00+00:00")
    assert publish_candidate(None, {**deploy, "result": "failed"}) == (None, None)


def test_morning_summary_ignores_interrupted_runs():
    run = {"kind": "drill:kill-job", "result": "failed", "summary": {"interrupted": True},
           "started_at": NOW - timedelta(hours=10), "finished_at": NOW - timedelta(hours=10)}
    assert not any("Failed tests" in p for p in build(tests=[run])["problems"])
