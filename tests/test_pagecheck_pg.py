"""The website's own page check (city/web/pagecheck.py) against PostgreSQL."""

from .conftest import needs_pg
from .test_phase4_pg import JOB, city, ready_project  # noqa: F401  (fixture)

pytestmark = needs_pg


def test_every_page_renders_signed_in_and_a_failing_page_is_reported(city):  # noqa: F811
    from city.web import pagecheck

    pid = ready_project(city)
    city.call(city.records.job_create, pid, JOB["title"], JOB["goal"], done_criteria=JOB["done_criteria"])
    inner = city.app.app.state.inner
    result = city.call(pagecheck.check_pages, city.app, inner)
    assert result["checked"] >= 15, result
    assert result["failures"] == [], result          # every current page renders for a signed-in admin

    async def boom():
        raise RuntimeError("template broke")
    inner.add_api_route("/pagecheck-boom", boom, methods=["GET"])
    result = city.call(pagecheck.check_pages, city.app, inner)
    assert any(f["path"] == "/pagecheck-boom" for f in result["failures"]), result
    # The temporary session is gone afterwards.
    assert city.call(city.store.admin_list)
