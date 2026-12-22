import asyncio
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from datetime import UTC, datetime

from city.dispatcher.ideas import idea_due, idea_job
from city.web.routes import projects as projects_route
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


def test_idea_settings_normalize_topics_and_validate_limits():
    assert validate_idea_settings("09:00", "improve", "  Design  \n\nAccessibility \n", "3") == [
        "Design", "Accessibility",
    ]
    assert validate_idea_settings("09:00", "both", "", 1) == []
    with pytest.raises(ValueError, match="no more than 10"):
        validate_idea_settings("09:00", "both", "\n".join(f"Topic {n}" for n in range(11)), 1)
    with pytest.raises(ValueError, match="200 characters"):
        validate_idea_settings("09:00", "both", "x" * 201, 1)
    for count in ("", "0", "6", "1.5", "-1"):
        with pytest.raises(ValueError, match="between 1 and 5"):
            validate_idea_settings("09:00", "both", "", count)


def test_project_action_saves_valid_idea_settings_and_rejects_invalid_values(monkeypatch):
    class Records:
        saved = None

        async def project_get(self, _project_id):
            return {"id": 17, "name": "ideas", "status": "paused"}

        async def project_set_ideas(self, *args):
            self.saved = args

    records = Records()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(records=records)))
    form = {"enabled": "on", "time": "09:00", "focus": "improve",
            "topics": "Design\nAccessibility", "ideas_per_day": "3"}

    async def admin(_request):
        return SimpleNamespace(admin_name="admin")

    async def checked_form(_request, _session):
        return form

    monkeypatch.setattr(projects_route, "admin", admin)
    monkeypatch.setattr(projects_route, "checked_form", checked_form)
    monkeypatch.setattr(projects_route, "go", lambda _request, path: path)

    response = asyncio.run(projects_route.project_action(request, 17, "ideas"))
    assert response == "/projects/17"
    assert records.saved == (17, True, "09:00", "improve", ["Design", "Accessibility"], 3)

    records.saved = None
    form["ideas_per_day"] = "6"
    response = asyncio.run(projects_route.project_action(request, 17, "ideas"))
    assert "ideas per day must be between 1 and 5" in unquote(response)
    assert records.saved is None


def test_daily_idea_due_uses_utc_day_and_only_files_once():
    project = {"ideas_enabled": True, "ideas_time": "09:00"}
    assert not idea_due(project, datetime(2026, 12, 10, 8, 59, tzinfo=UTC), 0)
    assert idea_due(project, datetime(2026, 12, 10, 9, 0, tzinfo=UTC), 0)
    assert not idea_due(project, datetime(2026, 12, 10, 23, 59, tzinfo=UTC), 1)
    assert not idea_due(project, datetime(2026, 12, 11, 0, 0, tzinfo=UTC), 0)
    assert idea_due(project, datetime(2026, 12, 11, 9, 0, tzinfo=UTC), 0)
    assert not idea_due({**project, "ideas_enabled": False}, datetime(2026, 12, 10, 10, tzinfo=UTC), 0)


def test_daily_idea_due_allows_only_the_configured_count():
    project = {"ideas_enabled": True, "ideas_time": "09:00", "ideas_per_day": 3}
    now = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    assert idea_due(project, now, 0)
    assert idea_due(project, now, 2)
    assert not idea_due(project, now, 3)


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


def test_idea_job_targets_topic_and_shortens_only_the_title():
    topic = "A" * 61
    job = idea_job({}, datetime(2026, 12, 10, 9, tzinfo=UTC), [], [], topic)
    assert job["title"] == "Idea: 2026-12-10: " + "A" * 60
    assert f"on this topic: {topic}." in job["goal"]
    assert "start by reading README.md there" in job["goal"]
    assert "Do not change any file and make no commit" in job["goal"]
    assert job["capability"] == "research" and job["kind"] == "idea"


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


def turn_into_job(monkeypatch, form, converted=77):
    class Records:
        calls = []

        async def job_get(self, job_id):
            return {"id": job_id, "project_id": 17, "kind": "idea", "status": "in_review"}

        async def idea_convert(self, *args):
            self.calls.append(args)
            return converted

    records = Records()
    records.calls = []
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(records=records)))

    async def admin(_request):
        return SimpleNamespace(admin_name="admin")

    async def checked_form(_request, _session):
        return {"title": "Title", "goal": "Goal", "context": "Context", "done_criteria": "Done", **form}

    monkeypatch.setattr(jobs_route, "admin", admin)
    monkeypatch.setattr(jobs_route, "checked_form", checked_form)
    monkeypatch.setattr(jobs_route, "go", lambda _request, path: path)
    return asyncio.run(jobs_route.job_action(request, 42, "turn-into-job")), records.calls


def test_turn_into_job_creates_a_work_job_and_opens_it(monkeypatch):
    fields = (42, "admin", 17, "Title", "Goal", "Context", "Done")
    assert turn_into_job(monkeypatch, {}) == ("/jobs/77", [(*fields, "research")])
    assert turn_into_job(monkeypatch, {"capability": "hard"}) == ("/jobs/77", [(*fields, "hard")])


def test_turn_into_job_refuses_a_stale_idea_and_an_unknown_capability(monkeypatch):
    response, _ = turn_into_job(monkeypatch, {}, converted=None)
    assert response.status_code == 400
    response, calls = turn_into_job(monkeypatch, {"capability": "magic"})
    assert response.status_code == 400 and calls == []


def test_idea_conversion_reads_markdown_headings_and_other_label_names():
    """Some workers answer with Markdown headings (##Title, ## Why it matters): parsed too."""
    summary = "\n".join([
        "##Title", "Add a new language for the website", "",
        "## Why it matters", "Students abroad read English.", "",
        "### Files to change", "- src/app/[lang]/layout.tsx", "",
        "## Acceptance criteria", "- /en/ pages exist", "",
        "## Effort", "S",
    ])
    fields = idea_conversion_fields(summary)
    assert fields["title"] == "Add a new language for the website"
    assert fields["goal"] == "Add a new language for the website\n\nStudents abroad read English."
    assert fields["context"] == "- src/app/[lang]/layout.tsx"
    assert fields["done_criteria"].startswith("- /en/ pages exist") and "S" not in fields["context"]


def test_a_sentence_starting_with_a_label_word_is_not_a_label():
    fields = idea_conversion_fields("Title of the page is wrong; nothing else.")
    assert fields["title"] == "" and fields["goal"] == "Title of the page is wrong; nothing else."


def test_idea_prompt_gives_the_exact_report_format():
    from datetime import UTC, datetime

    from city.dispatcher.ideas import REPORT_FORMAT, idea_job

    job = idea_job({"ideas_focus": "both"}, datetime(2026, 12, 20, tzinfo=UTC), [], [])
    assert REPORT_FORMAT in job["goal"] and "Title: <one line" in job["goal"]
    assert idea_conversion_fields(REPORT_FORMAT.split("\n", 1)[1])["title"].startswith("<one line")


def test_a_topic_decides_how_big_its_idea_is():
    job = idea_job({}, datetime(2026, 12, 22, 9, tzinfo=UTC), [], [], "A bold new map")
    assert "small" not in job["goal"] and "A bold new map" in job["goal"] and "S, M or L" in job["goal"]
