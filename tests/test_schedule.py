"""The Schedule page's events: nightly run, tester, ideas, audit days, worker wake-ups,
self-publish, all sorted and limited to the period."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from city import schedule
from city.config import Settings


def make(now, **kw):
    s = Settings(security_nightly_utc="03:30", tester_weekly_day="sun", city_self_project="agentopolis-main",
                 security_auto_patch=True)
    args = {"projects": [{"name": "cw", "status": "active", "ideas_enabled": True, "ideas_time": "09:00",
                          "ideas_per_day": 2, "ideas_topics": ["Design"]}],
            "workers": [{"name": "Codex", "status": "sleeping", "available_at": now + timedelta(days=2)}],
            "audit": {"enabled": True, "days": ["tue"], "time": "22:00", "areas": ["bugs", "docs"], "minutes": 240,
                      "projects": True},
            "self_deploy": {"deployed": "a" * 40, "at": (now - timedelta(hours=3)).isoformat(), "result": "ok"},
            "self_publish": {}}
    args.update(kw)
    return s, schedule.events(s, now, **args)


def test_week_events_are_sorted_and_complete():
    now = datetime(2026, 12, 16, 2, 0, tzinfo=UTC)            # a Wednesday
    _, ev = make(now)
    titles = [e["title"] for e in ev]
    assert ev == sorted(ev, key=lambda e: e["at"])
    assert titles.count("Nightly security run") == 7
    assert "self-deploy of agentopolis-main's main" in ev[0]["detail"] and "image patch run" in ev[0]["detail"]
    assert "Weekly crash drills" in titles and "Daily ideas for cw" in titles
    assert any(t == "Audit day: planner audit run" and e["at"].weekday() == 1 for t, e in zip(titles, ev))
    assert "Codex wakes up" in titles
    publish = next(e for e in ev if e["title"] == "Self-publish to GitHub")
    assert publish["at"] == now + timedelta(hours=21)


def test_today_only_and_audit_already_ran():
    now = datetime(2026, 12, 22, 23, 0, tzinfo=UTC)           # Tuesday, after the audit time
    _, ev = make(now, days=1, audit_last="2026-12-22")
    assert all(e["at"] < datetime(2026, 12, 23, tzinfo=UTC) for e in ev)
    assert not any(e["title"].startswith("Audit day") for e in ev)


def test_page_is_in_the_menu():
    base = (Path(__file__).resolve().parents[1] / "city/web/templates/base.html").read_text()
    assert '("/schedule", _("Schedule"))' in base


def test_security_page_has_the_clear_button_and_phone_count():
    html = (Path(__file__).resolve().parents[1] / "city/web/templates/security.html").read_text()
    assert "/security/settings-changes/clear" in html and "phone" in html and "v.push_phones" in html
    js = (Path(__file__).resolve().parents[1] / "city/web/static/push.js").read_text()
    assert "withTimeout" in js and "r.message" in js


def test_ideas_for_you_tab_and_tile():
    root = Path(__file__).resolve().parents[1]
    assert "/jobs?status=ideas" in (root / "city/web/templates/jobs.html").read_text()
    assert '("ideas", _("Ideas for you"))' in (root / "city/web/templates/partials/city_live.html").read_text()
    assert "kind = 'idea' AND j.status = 'in_review'" in (root / "city/records/jobs.py").read_text()
