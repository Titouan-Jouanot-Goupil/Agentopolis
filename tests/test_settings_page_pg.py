"""The Settings page saves, applies, and resets allowlisted overrides."""

import pytest

from .conftest import needs_pg
from .test_phase3_pg import web
from .test_web import csrf_from

pytestmark = needs_pg


def test_settings_override_save_reset_and_reject_forbidden_key(web, tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.toml"
    settings_file.write_text("max_running = 3\n")
    monkeypatch.setenv("CITY_SETTINGS", str(settings_file))
    c = web()
    c.csrf = csrf_from(c.get("/city/settings"))

    page = c.get("/city/settings").text
    assert "max_running" in page and "File value" in page and "Applied value" in page
    saved = c.post("/city/settings/setting-save", data={
        "csrf": c.csrf, "key": "max_running", "value": "7",
    })
    assert saved.status_code == 303
    assert c.app.app.state.inner.state.settings.max_running == 7
    rows = c.portal.call(c.records.settings_overrides)
    assert rows[0]["key"] == "max_running" and rows[0]["value"] == 7

    rejected = c.post("/city/settings/setting-save", data={
        "csrf": c.csrf, "key": "allow_paid_workers", "value": "true",
    })
    assert rejected.status_code == 400
    assert c.app.app.state.inner.state.settings.allow_paid_workers is False

    reset = c.post("/city/settings/setting-reset", data={"csrf": c.csrf, "key": "max_running"})
    assert reset.status_code == 303
    assert c.portal.call(c.records.settings_overrides) == []
    assert c.app.app.state.inner.state.settings.max_running == 3
