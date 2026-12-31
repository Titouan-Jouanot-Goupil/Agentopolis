"""A worker sleeps on its CLI's own words, never on its model's: jobs do write about limits,
quotas and sign-ins (audit of 2026-12-23)."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from city.adapters import claude, codex, common, copilot, grok
from city.adapters.common import AdapterError, quota_fields, quota_reset

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)             # a Wednesday


@pytest.fixture(autouse=True)
def not_stopped(monkeypatch):
    monkeypatch.setattr(common, "_stopped_by_city", False)


@pytest.mark.parametrize("module,hit,answer", [
    (copilot, copilot.QUOTA_HIT_RE, "Done: the Usage page now shows the weekly limit of each worker"),
    (copilot, copilot.QUOTA_HIT_RE, "- quota exceeded is now a badge"),
    (codex, codex.USAGE_LIMIT_RE, "Fixed: \"You've hit your usage limit\" is now parsed"),
])
def test_a_finished_job_that_speaks_of_limits_is_finished(module, hit, answer):
    if answer.startswith("- "):
        answer = "The text " + answer[2:]
    assert quota_fields(["editing", answer, "Tests: 12 passed"], hit, module.QUOTA_RE, 0) == {}


def test_the_clis_own_message_counts_at_any_exit_code():
    for line in ("■ You've hit your usage limit. Try again at 3:12 PM.", "ERROR: You’ve hit your usage limit."):
        assert quota_fields([line], codex.USAGE_LIMIT_RE, codex.QUOTA_RE, 0)["quota"]
    assert quota_fields(["Error: quota exceeded"], copilot.QUOTA_HIT_RE, copilot.QUOTA_RE, 0)["quota"]
    assert quota_fields(["429 too many requests"], copilot.QUOTA_HIT_RE, copilot.QUOTA_RE, 1)["quota"]


def test_a_run_the_city_stopped_is_a_handoff_not_a_quota(monkeypatch):
    lines = ["    return min(exceeded, 429)", "the monthly limit of each plan"]
    assert quota_fields(lines, copilot.QUOTA_HIT_RE, copilot.QUOTA_RE, -2)["quota"]
    monkeypatch.setattr(common, "_stopped_by_city", True)
    assert quota_fields(lines, copilot.QUOTA_HIT_RE, copilot.QUOTA_RE, -2) == {}
    assert quota_fields(["Error: quota exceeded"], copilot.QUOTA_HIT_RE, copilot.QUOTA_RE, -2)["quota"]


def test_run_streaming_remembers_that_the_city_stopped_it(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "LOGS", tmp_path)
    watch = SimpleNamespace(poll_s=0.05, stop_reason=None, line=lambda _: None)

    def tick():
        watch.stop_reason = "time"
        return "time"
    watch.tick = tick
    common.run_streaming(["sleep", "20"], {"PATH": "/usr/bin:/bin"}, 30, cwd=tmp_path, watch=watch)
    assert common._stopped_by_city
    common.run_streaming(["true"], {"PATH": "/usr/bin:/bin"}, 30, cwd=tmp_path)
    assert not common._stopped_by_city


def test_a_claude_answer_about_limits_is_an_answer(monkeypatch):
    done = json.dumps({"type": "result", "is_error": False, "result": "usage limit reached is now translated"})
    code, extra = claude.finish(0, [done])
    assert code == 0 and "quota" not in extra
    limit = json.dumps({"type": "result", "is_error": True, "result": "You've hit your session limit · resets 3pm"})
    code, extra = claude.finish(1, [limit])
    assert extra["quota"] and extra["resets_at"]


def test_a_copilot_answer_about_sign_ins_is_an_answer(tmp_path):
    answer = ["Done: the test covers a worker that is not signed in."]
    code, extra = copilot.check(answer, 0, tmp_path / "none")
    assert code == 0 and "error" not in extra
    out = ["Error: No authentication information found.", "  - Start 'copilot' and run the '/login' command"]
    assert "not signed in" in copilot.check(out, 0, tmp_path / "none")[1]["error"]


@pytest.mark.parametrize("text,expected", [
    ("You've hit your session limit · resets 3:45pm", "2026-12-23T15:45"),
    ("resets 3pm (UTC)", "2026-12-23T15:00"),
    ("resets 8am", "2026-12-24T08:00"),
    ("resets Mon 12:00am", "2026-12-28T00:00"),
    ("resets Dec 26, 5pm (UTC)", "2026-12-26T17:00"),
    ("resets Jan 2 at 1am", "2027-01-02T01:00"),
])
def test_claudes_reset_times_are_read(text, expected):
    assert quota_reset([text], NOW).isoformat().startswith(expected)


def test_a_warning_after_groks_answer_is_not_a_failure():
    assert grok.parse_result(["{", '"result": "ok"', "}", "warning: update available"])["result"] == "ok"


def test_claude_never_runs_in_a_project_that_names_a_key(tmp_path):
    claude.refuse_paid_settings(tmp_path)
    folder = tmp_path / ".claude"
    folder.mkdir()
    (folder / "settings.json").write_text(json.dumps({"permissions": {}, "env": {"FOO": "1"}}))
    claude.refuse_paid_settings(tmp_path)
    for bad in ({"apiKeyHelper": "x.sh"}, {"env": {"ANTHROPIC_BASE_URL": "https://example.invalid"}}):
        (folder / "settings.local.json").write_text(json.dumps(bad))
        with pytest.raises(AdapterError, match="never runs"):
            claude.refuse_paid_settings(tmp_path)
