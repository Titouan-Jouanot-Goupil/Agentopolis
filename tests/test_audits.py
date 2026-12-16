"""Audit days: settings validation, when an audit is due, and the audit prompt."""

import json
from datetime import UTC, datetime
from pathlib import Path

from city import audits

REPO = Path(__file__).resolve().parents[1]


class Form(dict):
    def getlist(self, key):
        value = self.get(key, [])
        return value if isinstance(value, list) else [value]


def test_form_validation_and_normalize():
    settings, errors = audits.from_form(Form(enabled="on", days=["mon", "xxx", "fri"], time="21:30",
                                             areas=["bugs", "design", "evil"], projects="on", floor="5", minutes="90"))
    assert errors == []
    assert settings == {"enabled": True, "days": ["mon", "fri"], "time": "21:30", "areas": ["bugs", "design"],
                        "projects": True, "floor": 5, "minutes": 90}
    _, errors = audits.from_form(Form(enabled="on", days=[], time="25:00", areas=[], floor="80", minutes="5"))
    assert len(errors) == 5
    assert audits.normalize(None)["enabled"] is False and audits.normalize({"floor": 999})["floor"] == 50
    assert audits.normalize({})["areas"] == list(audits.AREAS)


def test_due_on_chosen_days_after_the_time_once_a_day():
    s = audits.normalize({"enabled": True, "days": ["tue"], "time": "09:00"})
    tue_morning = datetime(2026, 12, 15, 8, 59, tzinfo=UTC)      # a Tuesday
    tue_later = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    assert not audits.due(s, tue_morning, None)
    assert audits.due(s, tue_later, None)
    assert not audits.due(s, tue_later, "2026-12-15")              # already ran today
    assert not audits.due(s, datetime(2026, 12, 16, 10, tzinfo=UTC), None)   # Wednesday
    assert not audits.due({**s, "enabled": False}, tue_later, None)


def test_audit_prompt_lists_the_areas_floor_and_projects(monkeypatch):
    from city.planner import review

    captured = {}
    monkeypatch.setattr(review, "locked_run",
                        lambda rid, prompt, minutes, what: captured.update(prompt=prompt, minutes=minutes) or 0)
    monkeypatch.setenv("CITY_AUDIT_JSON", json.dumps({"enabled": True, "days": ["tue"], "areas": ["docs", "security"],
                                                "projects": False, "floor": 7, "minutes": 60}))
    assert review.audit(["--id", "3"]) == 0
    prompt = captured["prompt"]
    assert "1. Docs:" in prompt and "2. Security and disk/perf:" in prompt and "Bugs and tests" not in prompt
    assert "about 7% of the Pro allowance" in prompt and "Audit the city only." in prompt
    assert captured["minutes"] == 60 and "list_jobs" in prompt


def test_planner_page_has_the_audit_form():
    html = (REPO / "city/web/templates/planner.html").read_text()
    assert 'action="{{ base_path }}/planner/audit"' in html and 'name="floor"' in html and 'name="days"' in html
