"""Phase 5 without a database: reading reset times from quota messages, when a
sleeping worker wakes, quota fields in reports, the pickup note in the prompt,
worker file limits, the planner's --continue, and the city's version."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from city.adapters.common import build_prompt, quota_fields, quota_reset
from city.adapters.codex import QUOTA_RE as CODEX_QUOTA_RE, USAGE_LIMIT_RE
from city.adapters.aider import QUOTA_RE as AIDER_QUOTA_RE, RATE_LIMITED_RE
from city.dispatcher.quota import MAX_SLEEP, backoff, next_daily, parse_utc, wake_time
from city.dispatcher.helpers import clean_report, remove_file_safely
from city.planner.__main__ import claude_command, has_conversation
from city.version import city_version, version_text
from city.workers.files import load_worker_text

NOW = datetime(2026, 12, 6, 20, 0, 0, tzinfo=UTC)


# ---------- reset times ----------

@pytest.mark.parametrize("line, expected", [
    # Codex 0.172.0: a clock time in the container's zone (UTC), today or tomorrow
    ("ERROR: You’ve hit your usage limit. Try again at 11:45 PM.", datetime(2026, 12, 6, 23, 45, tzinfo=UTC)),
    ("You've hit your usage limit. Try again at 3:12 AM.", datetime(2026, 12, 7, 3, 12, tzinfo=UTC)),
    ("You've hit your usage limit. Try again at Dec 9th, 2026 3:12 PM.", datetime(2026, 12, 9, 15, 12, tzinfo=UTC)),
    ("usage limit, or try again at Jan 1st, 2027 12:05 AM.", datetime(2027, 1, 1, 0, 5, tzinfo=UTC)),
    # durations
    ("You've hit your usage limit. Try again in 3 hours.", NOW + timedelta(hours=3)),
    ("try again in 4 days 2 hours 31 minutes", NOW + timedelta(days=4, hours=2, minutes=31)),
    ("Rate limit reached for model. Please try again in 7m12.5s.", NOW + timedelta(minutes=7, seconds=12.5)),
    ("litellm.RateLimitError: ... Please retry in 37.270468155s.", NOW + timedelta(seconds=37.270468155)),
    ("quota resets in 2h, 30m", NOW + timedelta(hours=2, minutes=30)),
    ("retry after 90 seconds", NOW + timedelta(seconds=90)),
    ('"retryDelay": "41s"', NOW + timedelta(seconds=41)),
    ("Retry-After: 120", NOW + timedelta(seconds=120)),
    # an exact time
    ("limit reached, resets at 2026-12-07T10:00:00Z", datetime(2026, 12, 7, 10, 0, tzinfo=UTC)),
    ("try again after 2026-12-07 08:30:00+01:00", datetime(2026, 12, 7, 7, 30, tzinfo=UTC)),
])
def test_quota_reset_reads_the_message(line, expected):
    got = quota_reset(["noise", line, "more noise"], NOW)
    assert got == expected


@pytest.mark.parametrize("line", [
    "You've hit your usage limit. Try again later.",
    "Upgrade to Plus to continue using Codex (https://openai.com/chatgpt/pricing).",
    "Retrying in 0.2 seconds...",                  # Aider's own short retries are not the reset
    "try again at 25:61",
    "the build took 3 hours",
])
def test_quota_reset_without_a_time(line):
    assert quota_reset([line], NOW) is None


def test_quota_reset_takes_the_latest_line():
    lines = ["try again in 1 hour", "...", "try again in 5 minutes"]
    assert quota_reset(lines, NOW) == NOW + timedelta(minutes=5)


def test_quota_fields_trust_the_specific_message_only():
    out = ["working...", "ERROR: You've hit your usage limit. Try again in 2 hours."]
    q = quota_fields(out, USAGE_LIMIT_RE, CODEX_QUOTA_RE, 0)          # trusted even at exit 0
    assert q["quota"] is True and q["resets_at"] and "usage limit" in q["quota_message"]
    # A job's own output that talks about rate limits is not a quota stop when the CLI succeeded...
    assert quota_fields(["added a rate limit to the API (429)"], USAGE_LIMIT_RE, CODEX_QUOTA_RE, 0) == {}
    # ...but counts when the CLI failed with it.
    assert quota_fields(["stream error: 429 Too Many Requests"], USAGE_LIMIT_RE, CODEX_QUOTA_RE, 1)["quota"]
    a = quota_fields(["litellm.RateLimitError: RateLimitError: quota exceeded"], RATE_LIMITED_RE, AIDER_QUOTA_RE, 0)
    assert a["quota"] is True and a["resets_at"] is None
    # What Aider 0.86.2 really prints (exit 0) when an Ollama-style server answers 429:
    seen = ['litellm.APIConnectionError: Ollama_chatException - {"error": "rate limit reached for the drill'
            ' model: try again in 20 minutes"}', "Retrying in 32.0 seconds...",
            'litellm.APIConnectionError: Ollama_chatException - {"error": "rate limit reached for the drill'
            ' model: try again in 20 minutes"}', ""]
    a = quota_fields(seen, RATE_LIMITED_RE, AIDER_QUOTA_RE, 0)
    assert a["quota"] is True and a["resets_at"] and "try again in 20 minutes" in a["quota_message"]
    assert quota_fields(["litellm.APIConnectionError: connection refused"], RATE_LIMITED_RE, AIDER_QUOTA_RE, 0) == {}
    assert quota_fields(["timeout after 124"], RATE_LIMITED_RE, AIDER_QUOTA_RE, 124) == {}


# ---------- when a worker wakes ----------

def test_wake_time_order_error_daily_backoff():
    later = (NOW + timedelta(hours=2)).isoformat()
    assert wake_time({"resets_at": later}, {"reset": "daily"}, 0, NOW) == (NOW + timedelta(hours=2), "error")
    # a time in the past, or none: the worker file's daily reset, else back-off
    past = (NOW - timedelta(hours=1)).isoformat()
    assert wake_time({"resets_at": past}, {"reset": "daily", "reset_time": "07:00"}, 0, NOW) == \
        (datetime(2026, 12, 7, 7, 0, tzinfo=UTC), "daily")
    assert wake_time({}, {"reset": "daily"}, 0, NOW) == (datetime(2026, 12, 7, 0, 0, tzinfo=UTC), "daily")
    monthly = {"reset": "monthly"}
    assert wake_time({}, monthly, 40, datetime(2026, 12, 28, 5, tzinfo=UTC)) == (datetime(2027, 1, 1, tzinfo=UTC), "monthly")
    assert wake_time({}, monthly, 0, datetime(2026, 12, 7, 5, tzinfo=UTC))[0] == datetime(2026, 12, 15, 5, tzinfo=UTC)
    assert wake_time({}, monthly, 0, datetime(2027, 1, 1, 0, 1, tzinfo=UTC))[1] == "backoff"    # the reset may lag
    assert wake_time({}, {"reset": "backoff"}, 0, NOW) == (NOW + timedelta(minutes=15), "backoff")
    assert wake_time({"resets_at": "soon"}, {}, 2, NOW) == (NOW + timedelta(minutes=60), "backoff")


def test_wake_time_is_bounded():
    soon = (NOW + timedelta(seconds=5)).isoformat()
    assert wake_time({"resets_at": soon}, {}, 0, NOW)[0] == NOW + timedelta(minutes=1)
    far = (NOW + timedelta(days=60)).isoformat()
    assert wake_time({"resets_at": far}, {}, 0, NOW)[0] == NOW + MAX_SLEEP


def test_backoff_steps_and_daily():
    assert [backoff(n).total_seconds() // 60 for n in range(6)] == [15, 30, 60, 120, 120, 120]
    assert next_daily("19:00", NOW) == datetime(2026, 12, 7, 19, 0, tzinfo=UTC)
    assert next_daily("21:30", NOW) == datetime(2026, 12, 6, 21, 30, tzinfo=UTC)
    assert next_daily("nonsense", NOW) == datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
    assert parse_utc("2026-12-07T10:00:00") == datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    assert parse_utc(12) is None and parse_utc("x" * 50) is None


# ---------- reports, files, prompt ----------

def test_clean_report_keeps_quota_fields_checked():
    raw = json.dumps({"outcome": "quota", "quota": True, "resets_at": "2026-12-07T10:00:00+00:00",
                      "quota_message": "m" * 900}).encode()
    r = clean_report(raw)
    assert r["outcome"] == "quota" and r["quota"] is True and r["resets_at"] == "2026-12-07T10:00:00+00:00"
    assert len(r["quota_message"]) == 500
    r = clean_report(json.dumps({"quota": True, "resets_at": "<script>"}).encode())
    assert r["quota"] is True and r["resets_at"] is None
    assert "quota" not in clean_report(json.dumps({"quota": "yes"}).encode())


def test_remove_file_safely_removes_a_link_not_its_target(tmp_path):
    target = tmp_path / "keep"
    target.write_text("kept")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "report.json").symlink_to(target)
    remove_file_safely(logs, "report.json")
    assert not (logs / "report.json").exists() and target.read_text() == "kept"
    remove_file_safely(logs, "report.json")           # already gone: fine


def test_prompt_tells_the_next_worker_to_continue():
    job = {"id": 9, "title": "Greet", "goal": "Write GREETING.md", "base_commit": "a" * 40}
    assert "Earlier work" not in build_prompt(job)
    text = build_prompt({**job, "resumed_from": "quota"})
    assert "## Earlier work on this job" in text and "ran out of quota" in text
    assert f"git log --stat {'a' * 12}..HEAD" in text
    assert "its container was stopped" in build_prompt({**job, "resumed_from": "killed"})


WORKER = """
name = "W"
adapter = "aider"
capabilities = ["cheap"]
enabled = true
[cost]
class = "free"
[model]
name = "ollama_chat/x"
[limits]
"""


def test_worker_file_reset_settings():
    wf = load_worker_text("w", WORKER + 'reset = "daily"\nreset_time = "07:00"\n')
    assert not wf.errors and wf.limits["reset"] == "daily" and wf.limits["reset_time"] == "07:00"
    assert load_worker_text("w", WORKER + 'reset = "from_error"\n').limits["reset"] == "from_error"
    assert any("reset must be" in e for e in load_worker_text("w", WORKER + 'reset = "hourly"\n').errors)
    assert any("reset_time" in e for e in load_worker_text("w", WORKER + 'reset_time = "7am"\n').errors)


# ---------- planner and version ----------

def test_planner_continues_the_last_conversation(tmp_path):
    home, projects = tmp_path / "home", tmp_path / "srv" / "city" / "projects"
    assert not has_conversation(home, projects) and claude_command(home, projects) == ["claude"]
    folder = home / ".claude" / "projects" / str(projects).replace("/", "-").replace("_", "-")
    folder.mkdir(parents=True)
    (folder / "memory").mkdir()
    assert claude_command(home, projects) == ["claude"]          # no conversation file yet
    (folder / "0b1c.jsonl").write_text("{}\n")
    assert claude_command(home, projects) == ["claude", "--continue"]


def test_version_from_the_build_file(tmp_path, monkeypatch):
    city_version.cache_clear()
    monkeypatch.delenv("CITY_BUILD_INFO", raising=False)
    plain = city_version()
    assert plain["commit"] is None and version_text(plain) == plain["version"]
    build = tmp_path / "build.json"
    build.write_text(json.dumps({"commit": "e76a233", "date": "2026-12-06", "changes": False}))
    monkeypatch.setenv("CITY_BUILD_INFO", str(build))
    city_version.cache_clear()
    assert version_text() == f"{plain['version']} · e76a233 (2026-12-06)"
    build.write_text(json.dumps({"commit": "<b>", "date": "x", "changes": True}))
    city_version.cache_clear()
    assert city_version()["commit"] is None                      # only a hex commit is shown
    build.write_text(json.dumps({"commit": "abc1234", "changes": True}))
    city_version.cache_clear()
    assert version_text().endswith("abc1234 + uncommitted changes")
    city_version.cache_clear()
