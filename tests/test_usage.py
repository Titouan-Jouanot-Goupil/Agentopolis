from datetime import date

from city.web.routes.usage import aggregate_jobs, read_planner_estimate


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
