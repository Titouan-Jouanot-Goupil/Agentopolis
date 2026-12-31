"""Dates on the website, in display_timezone."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from city.config import ConfigError, Settings, apply_overrides
from city.web import localtime

from .conftest import needs_pg
from .test_phase4_pg import admin_session, city  # noqa: F401  (fixture)

WINTER, SUMMER = datetime(2026, 12, 17, 9, 41, tzinfo=UTC), datetime(2026, 7, 17, 9, 41, tzinfo=UTC)


@pytest.fixture
def paris():
    token = localtime._zone.set("Europe/Paris")
    yield
    localtime._zone.reset(token)


def test_utc_is_the_default():
    assert localtime.fmt_dt(WINTER) == "2026-12-17 09:41 UTC" and localtime.fmt_dt(None) == ""
    assert localtime.utc_time("09:00") == "09:00 UTC"


def test_paris_in_winter_and_summer(paris):
    assert localtime.fmt_dt(WINTER) == "2026-12-17 10:41 CET"
    assert localtime.fmt_dt(SUMMER) == "2026-07-17 11:41 CEST"
    assert localtime.fmt_dt("2026-12-17T09:41:12.5Z") == localtime.fmt_dt("2026-12-17T09:41:12") == "2026-12-17 10:41 CET"
    assert localtime.fmt_dt("soon") == "soon"
    assert localtime.fmt_time(WINTER) == "10:41 CET"
    assert localtime.utc_time("09:00", WINTER) == "09:00 UTC (10:00 CET)"


def test_the_setting_is_checked_and_editable():
    assert Settings().display_timezone == "UTC"
    assert apply_overrides(Settings(), [{"key": "display_timezone", "value": "Europe/Paris"}]).display_timezone == "Europe/Paris"
    for bad in ("Paris", "", "../etc/passwd"):
        with pytest.raises(ConfigError, match="display_timezone"):
            Settings(display_timezone=bad)


def test_no_template_formats_a_time_by_itself():
    for f in (Path(localtime.__file__).parent / "templates").rglob("*.html"):
        text = f.read_text(encoding="utf-8")
        assert "strftime" not in text and "}} UTC" not in text, f.name


@needs_pg
def test_pages_show_the_zone(city):  # noqa: F811
    admin_session(city)
    state = city.app.app.state.inner.state if hasattr(city.app, "app") else city.app.state.inner.state
    state.settings = replace(state.settings, display_timezone="Asia/Tokyo")
    assert " JST" in city.get("/city/schedule").text
    assert "09:30 UTC (18:30 JST)" in city.get("/city/security").text or "JST" in city.get("/city/planner").text
