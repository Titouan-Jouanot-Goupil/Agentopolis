"""What a deploy does when something goes wrong half-way (audit of 2026-12-23, D-01 to D-10):
all images or none, nothing left behind by a crash, no failure called a success."""

import asyncio
import contextlib
import io
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import pytest

from city.config import Settings
from city.security import patch, selfdeploy, service, summary
from city.tester import service as tester
from city.tester import website

from .test_phase7 import FakeRecords, fake_run, run_patch  # noqa: F401  (fixture)


def results(row):
    return {i["image"]: i["result"] for i in row["images"]}


# ---------- one image fails its tests ----------

def test_a_deploy_replaces_nothing_when_one_image_fails(fake_run):  # noqa: F811
    docker, reports, _, state = fake_run
    state["canary"] = (False, "the test suite failed on the throwaway stack")
    before = docker.images["city-planner:latest"]["Id"]
    result, row, records = run_patch(docker, force=True, all_or_nothing=True)
    assert result == "rolled_back" and docker.images["city-planner:latest"]["Id"] == before
    assert results(row)["city-app"] == "rolled_back" and "rolled_out" not in results(row).values()
    assert records.pauses == []                                      # no service was touched at all
    assert any(k == "incident" and "city-app" in m for k, m in reports)


def test_an_ordinary_run_goes_on_with_the_others_but_is_not_ok(fake_run):  # noqa: F811
    docker, reports, _, state = fake_run
    state["canary"] = (False, "the test suite failed on the throwaway stack")
    result, row, _ = run_patch(docker, force=True)
    assert result == "rolled_back"                                   # it used to end "ok": nobody was told
    assert results(row)["city-app"] == "rolled_back" and results(row)["city-planner"] == "rolled_out"
    assert any(k == "patch-post" and "city-app: rolled_back" in m for k, m in reports)


# ---------- a service fails after the others were rolled out ----------

def test_a_deploy_that_stops_half_way_puts_every_image_back(fake_run, monkeypatch):  # noqa: F811
    docker, _, _, _ = fake_run
    before = {t: docker.images[t]["Id"] for t in ("city-db:latest", "city-app:latest")}

    async def healthy(self, svc, timeout=0):
        new = docker.images["city-planner:latest"]["Id"] != planner
        return (False, "not healthy") if svc == "planner" and new else (True, "running, healthy")
    planner = docker.images["city-planner:latest"]["Id"]
    monkeypatch.setattr(patch.PatchRun, "healthy", healthy)
    result, row, _ = run_patch(docker, force=True, all_or_nothing=True)
    assert result == "rolled_back"
    assert {t: docker.images[t]["Id"] for t in before} == before     # never two commits at once
    assert docker.images["city-planner:latest"]["Id"] == planner
    assert "rolled_out" not in results(row).values()


def test_no_candidate_image_is_left_behind():
    """Multi-GB images a refused or interrupted build left: five of them filled the disk once."""
    from city.security import diskclean

    class Docker:
        tags = ["city-app:latest", "city-app:candidate", "city-worker-kiro:candidate", "other:candidate"]

        async def images(self):
            return [{"Id": t, "RepoTags": [t]} for t in self.tags]

        async def image_remove(self, name):
            self.tags.remove(name)
            return True
    docker = Docker()
    asyncio.run(diskclean.remove_candidates(docker, lambda _: None))
    assert docker.tags == ["city-app:latest", "other:candidate"]


def test_images_stay_when_the_running_containers_are_unknown():
    from city.security import diskclean

    class Docker:
        async def images(self):
            return [{"Id": "a", "RepoTags": ["city-worker-x:previous"]}, {"Id": "b", "RepoTags": ["city-worker-x:latest"]}]

        async def list(self, *_, **__):
            raise OSError("no socket")

        async def image_remove(self, name):
            raise AssertionError("removed " + name)
    asyncio.run(diskclean.prune_previous(Docker(), lambda _: None))


def test_a_database_error_while_saving_the_log_does_not_fail_the_run(monkeypatch):
    monkeypatch.setattr(patch, "FLUSH_INTERVAL", 0.01)

    class Down(FakeRecords):
        async def patch_update(self, rid, items, log, result=None):
            if result is None:
                raise ConnectionError("the database restarts")
            await super().patch_update(rid, items, log, result)

    async def body():
        run = patch.PatchRun(None, Down(), trigger="test")

        async def work():
            await asyncio.sleep(0.05)
            return "ok"
        monkeypatch.setattr(run, "_run", work)
        assert await run.run() == "ok"
    asyncio.run(body())


# ---------- a reboot in the middle ----------

class State:
    def __init__(self, **state):
        self.state = state

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_delete(self, key):
        self.state.pop(key, None)


def test_a_self_deploy_cut_by_a_reboot_is_undone_and_tried_again(monkeypatch):
    back = []

    async def revert(previous):
        back.append(previous)
        return True, ""
    monkeypatch.setattr(selfdeploy, "revert", revert)
    records = State(**{selfdeploy.STATE_KEY: {"deployed": "old", "deploying": {"target": "new" * 5, "previous": "old"}}})
    svc = service.SecurityService(Settings(), records, None)
    asyncio.run(svc._undo_interrupted_deploy())
    state = records.state[selfdeploy.STATE_KEY]
    assert back == ["old"] and "deploying" not in state and state["result"] == "interrupted"
    assert "failed" not in state                                     # the commit is not to blame: it is tried again
    asyncio.run(svc._undo_interrupted_deploy())
    assert back == ["old"]                                           # once


def test_a_night_cut_by_a_restart_starts_again_once():
    records = State(security_nightly={"date": "2026-12-23", "started": "x", "tries": 1})
    svc = service.SecurityService(Settings(), records, None)
    asyncio.run(svc._night_again())
    now = datetime(2026, 12, 23, 3, 40, tzinfo=UTC)
    assert service.nightly_due(now, "03:30", records.state["security_nightly"]["date"])
    records.state["security_nightly"] = {"date": "2026-12-23", "started": "x", "tries": 2}
    asyncio.run(svc._night_again())
    assert records.state["security_nightly"]["date"] == "2026-12-23"         # not a third time
    records.state["security_nightly"] = {"date": "2026-12-23", "started": "x", "finished": "y", "tries": 1}
    asyncio.run(svc._night_again())
    assert records.state["security_nightly"].get("finished")


def test_the_security_service_failing_on_its_new_image_is_not_a_good_deploy(monkeypatch, tmp_path):
    said = []
    monkeypatch.setattr(patch.report, "request", lambda kind, message, rollback=None: said.append(message))

    class Records(State):
        async def patch_run(self, rid):
            return {"images": [{"image": "city-security", "result": "self_update_started"}], "log": "", "result": "ok"}

        async def patch_update(self, rid, items, log, result=None):
            self.saved = result

        async def push_subscriptions(self):
            return []
    records = Records(**{selfdeploy.STATE_KEY: {"deployed": "abc", "result": "ok", "run": 7},
                         patch.LIVE_KEY: {"commit": "abc", "run": 7}})
    monkeypatch.setattr(patch, "SELF_UPDATE_FILE", tmp_path / "result.json")
    (tmp_path / "result.json").write_text('{"run": "7", "ok": false, "log": []}')
    asyncio.run(patch.finish_self_update(records, log=lambda _: None))
    assert records.saved == "rolled_back" and "security service failed" in said[0]
    assert records.state[selfdeploy.STATE_KEY]["failed"] == "abc"
    assert patch.LIVE_KEY not in records.state                       # nothing to publish


# ---------- what the admin is told ----------

NOW = datetime(2026, 12, 23, 9, 45, tzinfo=UTC)


def night(**kw):
    ok = {"finished_at": NOW - timedelta(hours=6), "result": "ok"}
    return summary.build(NOW, **{**dict(
        nightly={"date": "2026-12-23", "finished": "2026-12-23T04:00:00"}, self_publish={}, self_project="city",
        self_deploy={"result": "ok", "deployed": "abc", "at": (NOW - timedelta(hours=5)).isoformat()},
        patch_runs=[], backups=[{"at": NOW - timedelta(hours=6), "result": "ok"}], tests=[], findings={},
        disk_pct=50.0, scans=[ok]), **kw})


def test_an_old_failure_is_not_repeated_every_morning():
    assert night()["ok"]
    stale = {"result": "ok", "deployed": "new", "failed": "old", "at": (NOW - timedelta(hours=5)).isoformat()}
    assert night(self_deploy=stale)["ok"]
    assert not night(self_deploy={"result": "rolled_back", "failed": "new", "at": stale["at"]})["ok"]


def test_scans_that_stopped_working_are_said():
    old = {"finished_at": NOW - timedelta(days=4), "result": "ok"}
    broken = {"finished_at": NOW - timedelta(hours=6), "result": "failed"}
    assert "No vulnerability scan" in " ".join(night(scans=[broken, old])["problems"])


# ---------- the tester ----------

@pytest.mark.parametrize("kind", [k for k in tester.KINDS if k not in ("health", "website")])
def test_every_scheduled_kind_has_its_time(kind):
    """The layout check had none: the tester would have crashed in a loop each Sunday."""
    settings = Settings()
    assert ":" in tester.scheduled_at(kind, settings)
    sunday = datetime(2026, 12, 27, tzinfo=UTC)
    hh, mm = (int(x) for x in tester.scheduled_at(kind, settings).split(":"))
    due = tester.due(kind, sunday.replace(hour=hh, minute=mm), SimpleNamespace(
        **{**settings.__dict__, "public_url": "https://example.org", "tester_drills": True}), None, {})
    assert due


def test_a_failing_step_does_not_stop_the_tester(monkeypatch):
    svc = tester.TesterService(Settings(), None, None)
    seen = []

    async def nothing(*_):
        await asyncio.sleep(3600)

    async def step():
        seen.append(1)
        if len(seen) == 1:
            raise AttributeError("tester_layout_utc")
        raise asyncio.CancelledError
    real = asyncio.sleep
    monkeypatch.setattr(svc, "recover", lambda: real(0))
    monkeypatch.setattr(svc, "heartbeat", nothing)
    monkeypatch.setattr(svc, "boot_check", nothing)
    monkeypatch.setattr(svc, "step", step)
    monkeypatch.setattr(tester, "IncidentWatch", lambda *_: SimpleNamespace(run=nothing))
    monkeypatch.setattr(tester.asyncio, "sleep", lambda s: real(0) if s == 10 else real(s))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(svc.run_forever())
    assert len(seen) == 2


def test_every_route_module_is_in_the_signed_out_check():
    paths = {p for _, p in website.city_routes("/city")}
    assert {"/accounts", "/chat", "/news", "/schedule", "/usage", "/for-admins"} <= paths


def test_a_deploy_follows_its_own_run():
    """ship.py deploys what `city-security patch --image X` says it deployed: never another run's result."""
    from city.security import cli

    at = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)

    class Records:
        asked = 0

        async def stask_create(self, kind, by, options):
            self.asked += 1
            return 7 if self.asked == 3 else None               # a nightly patch is running at first

        async def stasks_recent(self, n):
            return [{"id": 7, "status": "done", "error": None, "started_at": at}]

        async def patch_runs(self, n):
            return [{"id": 12, "log": "mine", "started_at": at + timedelta(seconds=1), "result": "ok"},
                    {"id": 11, "log": "the nightly one", "started_at": at - timedelta(minutes=9), "result": "failed"}]

        async def patch_run(self, run_id):
            return next(r for r in await self.patch_runs(3) if r["id"] == run_id)
    real = asyncio.sleep
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(cli.asyncio, "sleep", lambda s: real(0)):
        assert asyncio.run(cli.follow_task(Records(), "patch", {"only": ["city-app"]})) == 0
    assert "patch run #12: ok" in out.getvalue() and "the nightly one" not in out.getvalue()


def test_the_suite_tests_the_installed_code():
    """In the city's image, /app/city is the installed package: a file left out of it fails a test there."""
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "Dockerfile")
    if text.exists():                                             # not in the image itself
        assert "ln -s" in text.read_text() and "city.__file__" in text.read_text()


@pytest.mark.parametrize("output,tries,ok", [
    ("urllib.error.URLError: <urlopen error [Errno -3] Temporary failure in name resolution>", 2, True),
    ("SyntaxError: invalid syntax", 1, False)])
def test_a_build_the_network_failed_is_tried_once_more(fake_run, monkeypatch, output, tries, ok):  # noqa: F811
    docker, *_ = fake_run
    monkeypatch.setattr(patch, "BLIP_WAIT", 0)
    real, seen = patch.Compose, []

    class Blinking(real):
        async def __call__(self, *args, **kw):
            if "build" in args:
                seen.append(args)
                if len(seen) == 1:
                    return 1, output
            return await super().__call__(*args, **kw)
    monkeypatch.setattr(patch, "Compose", Blinking)
    result, row, _ = run_patch(docker, only=["city-worker-codex"], force=True)
    assert len(seen) == tries and (result == "ok") is ok
    assert (results(row)["city-worker-codex"] == "rolled_out") is ok
