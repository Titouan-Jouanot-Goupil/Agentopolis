import asyncio
from types import SimpleNamespace

import pytest

from city.security import service
from city.security.selfupdate import UpdateResult


class Records:
    def __init__(self):
        self.state = {"city_release": {}}
        self.patch_rows = []

    async def state_set(self, key, value):
        self.state[key] = value

    async def state_get(self, key):
        return self.state.get(key)

    async def city_paused(self):
        return False

    async def patch_running(self):
        return False

    async def patch_start(self, trigger):
        self.patch_rows.append((trigger, None))
        return len(self.patch_rows)

    async def patch_update(self, run_id, images, log, result):
        self.patch_rows[run_id - 1] = (self.patch_rows[run_id - 1][0], log)


@pytest.mark.parametrize("applied,expected_force", [(True, True), (False, False)])
def test_nightly_forces_patch_only_after_release_applied(monkeypatch, applied, expected_force):
    records = Records()
    settings = SimpleNamespace(city_update_repo="owner/repo", city_update_mode="auto",
                               security_auto_patch=True)
    svc = service.SecurityService(settings, records, None)
    result = UpdateResult(applied=applied, lines=["update check"])
    monkeypatch.setattr(service.selfupdate, "apply", lambda *a, **k: _resolved(result))
    monkeypatch.setattr(service.scan, "scan", lambda *a, **k: _resolved({}))
    monkeypatch.setattr(svc, "backup", lambda: _resolved(None))
    monkeypatch.setattr(svc, "check_releases", lambda: _resolved(None))
    calls = []

    async def fake_patch(options, trigger, initial_log=None):
        calls.append((options, trigger, initial_log))
        return "ok"

    monkeypatch.setattr(svc, "patch", fake_patch)
    asyncio.run(svc.nightly())
    assert len(calls) == 1
    assert calls[0][0] == ({"force": True, "all_or_nothing": True} if expected_force else {})
    assert calls[0][1] == ("city release auto-update" if expected_force else "nightly")
    assert records.patch_rows == []


async def _resolved(value):
    return value
