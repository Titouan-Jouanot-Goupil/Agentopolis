"""The nightly credential check (job 310): Needs you, the project page, the dispatcher's schedule."""

import asyncio
from datetime import UTC, datetime

import pytest

from city.dispatcher import upkeep as service
from city.web.needs import CREDENTIAL_CHECKS_KEY, needs_you

PROJECT = {"id": 4, "name": "shop", "status": "active", "allow_pull_requests": True, "credential": "key1",
           "repo_url": "https://example.com/a/b.git", "default_branch": "main"}


@pytest.fixture(autouse=True, params=[0, 12], ids=["just after midnight", "noon"])
def hour(request, monkeypatch):
    """At both sides of the nightly check's hour: these tests passed or failed with the time of day."""
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 30, request.param, 30, tzinfo=tz)
    monkeypatch.setattr(service, "datetime", Clock)
    return request.param


class Records:
    def __init__(self, checks):
        self.state = {CREDENTIAL_CHECKS_KEY: checks}

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value

    async def project_list(self, include_archived=True):
        return [PROJECT]

    async def workers_list(self, include_removed=False):
        return []

    async def job_list(self, status=None, limit=1000):
        return []


def entry(**kw):
    return {"credential": "key1", "url": PROJECT["repo_url"], "date": "2026-12-22", "verdict": "refused",
            "kind": "ssh", "message": "ERROR: The key is read-only", "error": None, **kw}


def test_refusal_shows_with_message_and_deploy_key_steps():
    items = asyncio.run(needs_you(Records({"4": entry()})))
    item = next(i for i in items if i["key"] == "git-credential:shop")
    assert "read-only" in item["text"] and "Allow write access" in item["text"]


def test_token_steps_and_item_goes_away_when_check_passes():
    items = asyncio.run(needs_you(Records({"4": entry(kind="token")})))
    assert "new token" in next(i["text"] for i in items if i["key"] == "git-credential:shop")
    assert not [i for i in asyncio.run(needs_you(Records({"4": entry(verdict="ok", message="")}))) 
                if i["key"].startswith("git-credential")]


def test_stale_check_of_another_credential_is_ignored():
    items = asyncio.run(needs_you(Records({"4": entry(credential="old")})))
    assert not [i for i in items if i["key"].startswith("git-credential")]


class Svc:
    maybe = service.Upkeep.maybe_check_credentials
    check_credential = service.Upkeep.check_credential
    docker = object()
    projects_root = __import__("pathlib").Path("/nonexistent")

    class settings:
        git_hosts = ["example.com"]

    def __init__(self, records, answer):
        self.records, self.answer, self.calls = records, answer, 0
        self._credcheck_checked = 0.0

    async def git(self, op, spec, pdir, network, credential=None, **kw):
        self.calls += 1
        assert op == "pushcheck" and network
        return self.answer


def run_check(records, answer):
    svc = Svc(records, answer)
    asyncio.run(svc.maybe())
    return svc


def test_network_error_keeps_the_earlier_verdict_and_no_new_one(hour):
    rec = Records({"4": entry(date="2000-01-01")})
    svc = run_check(rec, (False, "git pushcheck took longer than 300 s", ""))
    saved = rec.state[CREDENTIAL_CHECKS_KEY]["4"]
    assert saved["verdict"] == "refused"
    if hour < service.CREDENTIAL_CHECK_HOUR:
        assert svc.calls == 0                    # tonight's check has not come yet
    else:
        assert svc.calls == 1 and saved["error"]
    rec2 = Records({})
    run_check(rec2, (True, {"verdict": "unreachable", "kind": "ssh", "message": "Could not resolve hostname"}, ""))
    assert rec2.state[CREDENTIAL_CHECKS_KEY]["4"]["verdict"] is None      # never a bad credential
    assert not [i for i in asyncio.run(needs_you(rec2)) if i["key"].startswith("git-credential")]


def test_runs_when_credential_changed_not_otherwise():
    today = service.datetime.now(UTC).date().isoformat()
    ok = (True, {"verdict": "ok", "kind": "ssh", "message": ""}, "")
    assert run_check(Records({"4": entry(date=today)}), ok).calls == 0
    rec = Records({"4": entry(date=today, credential="old")})
    assert run_check(rec, ok).calls == 1
    assert rec.state[CREDENTIAL_CHECKS_KEY]["4"]["verdict"] == "ok"
