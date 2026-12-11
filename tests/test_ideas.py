import pytest
from datetime import UTC, datetime

from city.dispatcher.ideas import idea_due, idea_job
from city.web.routes.projects import validate_idea_settings


@pytest.mark.parametrize("time", ["00:00", "09:00", "23:59"])
def test_idea_settings_accept_valid_time_and_focus(time):
    validate_idea_settings(time, "both")


@pytest.mark.parametrize("time", ["", "9:00", "24:00", "12:60", "12:00Z"])
def test_idea_settings_reject_invalid_time(time):
    with pytest.raises(ValueError, match="HH:MM"):
        validate_idea_settings(time, "new")


def test_idea_settings_reject_invalid_focus():
    with pytest.raises(ValueError, match="focus"):
        validate_idea_settings("09:00", "feature")


def test_daily_idea_due_uses_utc_day_and_only_files_once():
    project = {"ideas_enabled": True, "ideas_time": "09:00"}
    assert not idea_due(project, datetime(2026, 12, 10, 8, 59, tzinfo=UTC), False)
    assert idea_due(project, datetime(2026, 12, 10, 9, 0, tzinfo=UTC), False)
    assert not idea_due(project, datetime(2026, 12, 10, 23, 59, tzinfo=UTC), True)
    assert not idea_due(project, datetime(2026, 12, 11, 0, 0, tzinfo=UTC), False)
    assert idea_due(project, datetime(2026, 12, 11, 9, 0, tzinfo=UTC), False)
    assert not idea_due({**project, "ideas_enabled": False}, datetime(2026, 12, 10, 10, tzinfo=UTC), False)


def test_idea_job_includes_focus_and_existing_titles():
    job = idea_job({"ideas_focus": "improve"}, datetime(2026, 12, 10, 9, tzinfo=UTC),
                   ["Earlier idea"], ["Open task"])
    assert job["title"] == "Idea: 2026-12-10"
    assert "focus: improve" in job["goal"]
    assert "Do not change any file and make no commit" in job["goal"]
    assert job["capability"] == "research" and job["kind"] == "idea" and job["depends_on"] == []
    assert "Earlier idea" in job["context"]
    assert "Open task" in job["context"]
