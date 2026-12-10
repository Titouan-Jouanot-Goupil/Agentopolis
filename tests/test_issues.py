"""0.9.13: automatic issue runs (issue #27): only the repo owner's issues, fetched without a token, become a
planner run that files jobs or asks the admin."""

import json
import sys
import urllib.error

import pytest

from city import issues
from city.config import ConfigError, Settings
from city.planner import review

from .test_autonomy import write


def item(number, login="owner", assoc="OWNER", **extra):
    return {"number": number, "title": f"Issue {number}", "body": "Do it", "user": {"login": login},
            "author_association": assoc, "html_url": f"https://github.com/owner/repo/issues/{number}",
            "updated_at": "2026-12-10T08:00:00Z", **extra}


def test_only_the_owners_issues_come_back_never_pull_requests():
    got = issues.owners_issues([
        item(1), item(2, login="Owner"),                      # the owner, whatever the case of the login
        item(3, login="stranger", assoc="NONE"),              # a stranger
        item(4, login="owner", assoc="CONTRIBUTOR"),          # the right name, not the owner
        item(5, login="stranger", assoc="OWNER"),             # never trust one field alone
        item(6, pull_request={"url": "x"}),                   # a pull request
        {"number": "x"}, "junk",
    ], "owner")
    assert [i["number"] for i in got] == [1, 2]
    assert set(got[0]) == {"number", "title", "body", "author", "url", "updated_at"}


def test_fetch_asks_for_the_owners_open_issues_and_pages():
    urls = []

    def fetcher(url):
        urls.append(url)
        return [item(n) for n in range(1, 101)] if len(urls) == 1 else [item(150, body="x" * 20_000)]

    got = issues.fetch("owner/repo", fetcher)
    assert urls[0] == "https://api.github.com/repos/owner/repo/issues?state=open&creator=owner&per_page=100&page=1"
    assert len(urls) == 2 and urls[1].endswith("page=2")
    assert len(got) == 101 and got[-1]["number"] == 150 and len(got[-1]["body"]) == issues.MAX_BODY


def test_repo_names_and_errors(monkeypatch, capsys):
    assert issues.valid_repo("owner/repo") and issues.valid_repo("my-org/my.repo_2")
    for bad in ("", "owner", "owner/", "/repo", "a/b/c", "owner/..", "owner/re po", "-owner/repo", "o" * 40 + "/r"):
        assert not issues.valid_repo(bad), bad
    assert issues.main(["../etc"]) == 1 and "CITY-ERROR" in capsys.readouterr().out

    def denied(url, timeout=20):
        raise urllib.error.HTTPError(url, 403, "rate limited", {}, None)

    monkeypatch.setattr(issues, "get", denied)
    assert issues.main(["owner/repo"]) == 1 and "CITY-ERROR GitHub answered 403" in capsys.readouterr().out
    monkeypatch.setattr(issues, "get", lambda url, timeout=20: [item(7)])
    assert issues.main(["owner/repo"]) == 0
    out = json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])
    assert [i["number"] for i in out["issues"]] == [7]


def test_settings_are_off_by_default_and_checked():
    s = Settings()
    assert s.issues_repo == "" and s.issues_check_minutes == 60 and s.issues_per_run == 5
    assert Settings(issues_repo=" owner/repo ", issues_project="city").issues_repo == "owner/repo"
    for bad in ({"issues_repo": "not a repo"}, {"issues_check_minutes": 5}, {"issues_per_run": 0}):
        with pytest.raises(ConfigError):
            Settings(**bad)


def test_the_issues_prompt_frames_each_issue_and_caps_it():
    raw = json.dumps([{"number": 3, "title": "Add a button", "body": "z" * 9000, "url": "https://example.com/3"},
                      {"number": "x"}, {"number": 4, "title": "Empty", "body": ""}])
    numbers, text = review.issues_text(raw)
    assert numbers == [3, 4]
    assert "--- Issue #3: Add a button\nhttps://example.com/3\n" in text and "--- end of issue #3" in text
    assert text.count("z") == review.MAX_ISSUE_BODY and "(no text)" in text
    assert review.issues_text("not json") == ([], "")


def test_an_issues_run_streams_claude_with_the_issues_prompt(tmp_path, monkeypatch, capsys):
    fake = write(tmp_path / "fake_claude.py", "import json, os, sys\n"
                 "prompt = sys.argv[2]\n"
                 "assert 'Issue #9: Better logs' in prompt and 'city project \"agentopolis\"' in prompt\n"
                 "assert 'CITY_ISSUES_JSON' not in os.environ\n"          # the prompt has them; the shell does not
                 "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False,"
                 " 'result': '#9: jobs 12, 13.', 'num_turns': 4}))\n")
    real = review.claude_command
    monkeypatch.setattr(review, "claude_command", lambda prompt: [sys.executable, str(fake), "-p", prompt,
                                                                  *real(prompt)[3:]])
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(review, "PROJECTS", tmp_path)
    monkeypatch.setattr(review, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(review, "session_activity", lambda: None)
    monkeypatch.setattr(review, "paid_problems", lambda: [])
    monkeypatch.setenv("CITY_ISSUES_JSON", json.dumps([{"number": 9, "title": "Better logs", "body": "Please."}]))
    args = ["--id", "8", "--repo", "owner/repo", "--project", "agentopolis", "--minutes", "5"]
    assert review.issues(args) == 0
    out = json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])
    assert out["status"] == "done" and out["summary"] == "#9: jobs 12, 13." and out["turns"] == 4

    for bad in (["--id", "8", "--repo", "owner/repo", "--project", "../x"], ["--id", "8", "--project", "p"]):
        assert review.issues(bad) == 0
        assert json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])["status"] == "failed"
    monkeypatch.setenv("CITY_ISSUES_JSON", "[]")
    assert review.issues(args) == 0
    assert json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])["status"] == "failed"
    monkeypatch.setenv("CITY_ISSUES_JSON", json.dumps([{"number": 9, "title": "t", "body": "b"}]))
    monkeypatch.setattr(review, "paid_problems", lambda: ["ANTHROPIC_API_KEY is set"])
    assert review.issues(args) == 0
    assert "refused" in json.loads(capsys.readouterr().out.split("CITY-RESULT ", 1)[1])["error"]


def test_both_automatic_runs_get_the_for_admin_rule(tmp_path, monkeypatch, capsys):
    """The website shows "## For the admin" as the For admins page: every run is told to keep it to actions."""
    prompts = []

    def capture(prompt):
        prompts.append(prompt)
        return [sys.executable, "-c", "import json; print(json.dumps({'type': 'result', 'subtype': 'success',"
                " 'is_error': False, 'result': 'ok', 'num_turns': 1}))"]

    monkeypatch.setattr(review, "claude_command", capture)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    for name, value in (("PROJECTS", tmp_path), ("LOCK", tmp_path / "lock")):
        monkeypatch.setattr(review, name, value)
    monkeypatch.setattr(review, "session_activity", lambda: None)
    monkeypatch.setattr(review, "paid_problems", lambda: [])
    assert review.review(["--id", "1", "--jobs", "5"]) == 0
    monkeypatch.setenv("CITY_ISSUES_JSON", json.dumps([{"number": 9, "title": "t", "body": "b"}]))
    assert review.issues(["--id", "2", "--repo", "owner/repo", "--project", "agentopolis"]) == 0
    assert len(prompts) == 2 and all(review.FOR_ADMIN in p for p in prompts)
    assert "only what the admin must do" in review.FOR_ADMIN and "numbered steps" in review.FOR_ADMIN
    assert "still to do" in review.FOR_ADMIN and "issues?state=open" in review.FOR_ADMIN     # done items drop out
