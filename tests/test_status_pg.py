"""The Status page against real PostgreSQL: the dispatcher's snapshot saved in
city_state, then shown and refreshed by the page."""

import asyncio

from city.dispatcher import stats

from .conftest import needs_pg
from .test_phase4_pg import admin_session, city  # noqa: F401 - the fixture
from .test_stats import FakeDocker, proc  # noqa: F401 - the fixture

pytestmark = needs_pg


def test_status_page_shows_the_last_snapshot(city, proc, tmp_path):  # noqa: F811
    admin_session(city)
    assert city.get("/city/status").status_code == 200
    assert "No measurement yet" in city.get("/city/status").text
    snap = asyncio.run(stats.Sampler(FakeDocker(), tmp_path, proc).snapshot())
    city.call(city.records.stats_save, snap)
    page = city.get("/city/status").text
    assert '<a href="/city/status" aria-current="page">Status</a>' in page
    assert 'hx-get="/city/status/live" hx-trigger="every 30s"' in page
    assert "<meter" in page and "1.9 GiB" in page and "7.6 GiB" in page           # memory used of total
    assert "Docker images" in page and "12.0 GiB" in page and "Database" in page
    assert "job 7 on codex-free" in page and "city-web-1" in page
    assert "not reporting" not in page
    live = city.get("/city/status/live").text
    assert "<html" not in live and "Disk used by the city" in live
    city.call(city.records._exec, "UPDATE city_state SET updated_at = now() - interval '10 minutes'"
              " WHERE key = 'vm_stats'")
    assert "the dispatcher is not reporting" in city.get("/city/status").text


def test_status_page_needs_a_session(city):  # noqa: F811
    assert city.get("/city/status").status_code == 303
    assert city.get("/city/status/live").status_code == 303
