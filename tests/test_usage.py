from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

from city.web.i18n import TEMPLATE_GLOBALS
from city.web.routes.usage import aggregate_jobs, evaluated_max, read_planner_estimate, tokens_left, valid_quota, window_total


def test_aggregate_jobs_by_worker_and_day_with_unknowns():
    today = date(2026, 12, 10)
    rows = [
        {"worker": "Ada", "day": today, "tokens_used": "120"},
        {"worker": "Ada", "day": today, "tokens_used": None},
        {"worker": "Ada", "day": date(2026, 12, 7), "tokens_used": 30},
        {"worker": "Lin", "day": date(2026, 12, 6), "tokens_used": 999},
        {"worker": None, "day": today, "tokens_used": None},
    ]
    result = aggregate_jobs(rows, today)
    assert result["workers"] == {
        "Ada": {"today": 120, "today_unknown": 1, "week": 150, "week_unknown": 1,
                "total": 150, "total_unknown": 1},
        "Lin": {"today": 0, "today_unknown": 0, "week": 0, "week_unknown": 0,
                "total": 999, "total_unknown": 0},
        "Unassigned": {"today": 0, "today_unknown": 1, "week": 0, "week_unknown": 1,
                       "total": 0, "total_unknown": 1},
    }
    assert result["daily"][today]["Ada"] == {"tokens": 120, "unknown": 1}
    assert result["daily"][today]["Unassigned"] == {"tokens": 0, "unknown": 1}


def test_iso_week_starts_monday():
    result = aggregate_jobs([
        {"worker": "Ada", "day": date(2026, 12, 6), "tokens_used": 4},
        {"worker": "Ada", "day": date(2026, 12, 7), "tokens_used": 5},
    ], date(2026, 12, 10))
    assert result["workers"]["Ada"]["week"] == 5


def test_planner_estimate_missing_and_daily_values(tmp_path):
    path = tmp_path / "usage.json"
    assert read_planner_estimate(path) is None
    path.write_text('{"2026-12-10":{"input":5,"output":2,"cache_read":3,"cache_write":4}}')
    assert read_planner_estimate(path) == {
        date(2026, 12, 10): {"input": 5, "output": 2, "cache_read": 3, "cache_write": 4}
    }


def test_window_total_sums_runs_started_in_window_only():
    start = datetime(2026, 12, 10, 12, tzinfo=UTC)
    assert window_total([
        {"started_at": start - timedelta(seconds=1), "tokens_used": "90"},
        {"started_at": start, "tokens_used": "120"},
        {"started_at": start + timedelta(hours=1), "tokens_used": None},
    ], start) == 120


def test_window_total_can_exclude_current_job_before_adding_its_report():
    start = datetime(2026, 12, 10, 12, tzinfo=UTC)
    rows = [
        {"id": 10, "started_at": start, "tokens_used": "30"},
        {"id": 11, "started_at": start, "tokens_used": "20"},
    ]
    assert window_total(rows, start, exclude_job_id=10) + 40 == 60


def test_evaluated_max_without_hits_is_none():
    assert evaluated_max([], [], 24) is None


def test_evaluated_max_uses_largest_hit_window_and_ignores_outside_runs():
    hit1 = datetime(2026, 12, 10, 12, tzinfo=UTC)
    hit2 = datetime(2026, 12, 10, 18, tzinfo=UTC)
    runs = [
        {"started_at": hit1 - timedelta(hours=25), "tokens_used": "999"},
        {"started_at": hit1 - timedelta(hours=2), "tokens_used": "100"},
        {"started_at": hit1, "tokens_used": "50"},
        {"started_at": hit2 - timedelta(hours=1), "tokens_used": "200"},
        {"started_at": hit2, "tokens_used": None},
    ]
    assert evaluated_max([{"at": hit1}, {"at": hit2}], runs, 24) == {
        "tokens": 350, "at": hit2.isoformat()
    }


def test_invalid_quota_values_are_ignored():
    assert valid_quota({"quota": {"tokens": -3, "window_hours": True}}) == (None, 24)
    assert valid_quota({"quota": {"tokens": 500, "window_hours": 5}}) == (500, 5)
    assert tokens_left(500, 123) == 377
    assert tokens_left(500, 700) == 0


def test_usage_template_renders_quota_bar_and_unset_hint():
    template_dir = Path(__file__).resolve().parents[1] / "city" / "web" / "templates"
    env = Environment(loader=FileSystemLoader(template_dir))
    env.globals.update(TEMPLATE_GLOBALS)
    env.filters["dt"] = lambda value: str(value or "")
    html = env.get_template("usage.html").render(
        request=SimpleNamespace(url=SimpleNamespace(path="/city/usage")), base_path="/city",
        city_version="0.9.29", admin="admin", csrf="token", window_workers=[
            {"name": "Ada", "limit": 500, "hours": 5, "used": 200, "left": 300,
             "percent": 40, "resets_at": None, "observed": None, "limit_observed": False},
            {"name": "Lin", "limit": 900, "hours": 24, "used": 12, "left": 888,
             "percent": 0, "resets_at": None,
             "observed": {"tokens": 900, "at": "2026-12-10T12:00:00+00:00"}, "limit_observed": True},
            {"name": "No limit", "limit": None, "hours": 24, "used": 12, "left": None,
             "percent": 0, "resets_at": None, "observed": None, "limit_observed": False},
        ], workers={"Ada": {"today": 200, "today_unknown": 1, "week": 400, "week_unknown": 0,
                            "total": 600, "total_unknown": 2}},
        daily={date(2026, 12, 10): {"Ada": {"tokens": 200, "unknown": 1}}},
        days=[date(2026, 12, 10)], planner={}, planner_estimate=None)
    assert '<progress max="100" value="40"' in html
    assert '<progress max="100" value="0"' in html
    assert "900 tokens / 24h" in html and "(observed max, 2026-12-10)" in html
    assert "no maximum yet: evaluated at its first quota hit" in html and "[quota] tokens" in html
    assert '<div id="usage-page">' in html
    assert html.count('<section class="panel">') == 3
    assert html.count('<table class="stack">') == 4
    assert '<th scope="row">Ada</th>' in html and 'data-label="Quota window"' in html
    assert 'data-label="This ISO week"' in html and 'data-label="Unknown jobs"' in html
