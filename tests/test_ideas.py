import asyncio
from types import SimpleNamespace

import pytest
from datetime import UTC, datetime

from city.dispatcher.ideas import idea_due, idea_job
from city.web.routes.projects import validate_idea_settings
from city.web.routes import jobs as jobs_route
from city.web.routes.jobs import idea_conversion_fields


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
    assert "repository is the current working directory" in job["goal"]
    assert "start by reading README.md there" in job["goal"]
    assert "Do not change any file and make no commit" in job["goal"]
    assert job["capability"] == "research" and job["kind"] == "idea" and job["depends_on"] == []
    assert "Earlier idea" in job["context"]
    assert "Open task" in job["context"]


def test_idea_conversion_fields_use_the_report():
    summary = (
        "**Title:** Add usage metrics\n"
        "**Why it helps:** Admins can see trends.\n"
        "**Files involved:** city/stats.py and tests/test_stats.py\n"
        "**Done criteria:** Show the weekly totals.\n"
        "**Size:** S"
    )
    assert idea_conversion_fields(summary) == {
        "title": "Add usage metrics",
        "goal": "Add usage metrics\n\nAdmins can see trends.",
        "context": "city/stats.py and tests/test_stats.py",
        "done_criteria": "Show the weekly totals.\n\nRun the project's tests and report the counts.",
    }


def test_idea_conversion_goal_falls_back_to_whole_summary_when_a_part_is_missing():
    summary = "**Title:** Add usage metrics\n**Files involved:** city/stats.py"
    assert idea_conversion_fields(summary) == {
        "title": "Add usage metrics",
        "goal": summary,
        "context": "city/stats.py",
        "done_criteria": "",
    }


def test_idea_conversion_goal_falls_back_when_done_criteria_is_missing():
    summary = "**Title:** Add usage metrics\n**Why it helps:** Show trends.\n**Files involved:** city/stats.py"
    assert idea_conversion_fields(summary)["goal"] == summary


def test_idea_conversion_fields_accept_plain_headings_and_multiline_values():
    summary = (
        "Title: Add usage metrics\n"
        "Why it helps:\n"
        "Admins can see trends.\n"
        "It reduces repeated checks.\n"
        "Files involved:\n"
        "city/stats.py\n"
        "tests/test_stats.py\n"
        "Done criteria:\n"
        "Show the weekly totals.\n"
        "Keep exports working.\n"
        "Size: S"
    )
    assert idea_conversion_fields(summary) == {
        "title": "Add usage metrics",
        "goal": "Add usage metrics\n\nAdmins can see trends.\nIt reduces repeated checks.",
        "context": "city/stats.py\ntests/test_stats.py",
        "done_criteria": (
            "Show the weekly totals.\nKeep exports working.\n\n"
            "Run the project's tests and report the counts."
        ),
    }


def test_plain_idea_conversion_keeps_fallback_goal_when_done_is_missing():
    summary = "Title: Add usage metrics\nWhy it helps: Show trends.\nFiles involved: city/stats.py"
    assert idea_conversion_fields(summary)["goal"] == summary


def test_idea_conversion_preserves_markdown_multiline_sections():
    summary = (
        "**Title:** Add usage metrics\n"
        "**Why it helps:**\n"
        "Admins can see trends.\n"
        "\n"
        "It reduces repeated checks.\n"
        "**Files involved:**\n"
        "city/stats.py\n"
        "tests/test_stats.py"
    )
    fields = idea_conversion_fields(summary)
    assert fields["goal"] == summary
    assert fields["context"] == "city/stats.py\ntests/test_stats.py"


def test_turn_into_job_creates_a_research_work_job(monkeypatch):
    class Records:
        created = None

        async def job_get(self, job_id):
            return {"id": job_id, "project_id": 17, "kind": "idea", "status": "in_review"}

        async def job_create(self, *args, **kwargs):
            self.created = (args, kwargs)

        async def job_accept(self, job_id, admin_name):
            self.accepted = (job_id, admin_name)
            return True

    records = Records()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(records=records)))

    async def admin(_request):
        return SimpleNamespace(admin_name="admin")

    async def checked_form(_request, _session):
        return {"title": "Title", "goal": "Goal", "context": "Context", "done_criteria": "Done"}

    monkeypatch.setattr(jobs_route, "admin", admin)
    monkeypatch.setattr(jobs_route, "checked_form", checked_form)
    monkeypatch.setattr(jobs_route, "go", lambda _request, path: path)

    response = asyncio.run(jobs_route.job_action(request, 42, "turn-into-job"))
    assert response == "/jobs/42"
    assert records.created == ((17, "Title", "Goal", "Context", "Done"), {"capability": "research", "kind": "work"})
    assert records.accepted == (42, "admin")
