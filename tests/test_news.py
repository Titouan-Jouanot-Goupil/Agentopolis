"""The What's new page: CHANGELOG.md's version rows, and the dot in the menu."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from city import news

from .conftest import needs_pg
from .test_phase9_pg import city9  # noqa: F401

README = """## Status
| Phase | What | State |
|---|---|---|
| 7 | A whole phase | Built |
| 9.9 | An older thing | Built |
| 9.84 | The website in French: every page, `city/web/i18n.py` and [more](x.md) | Built |
| 9.84 | Fix: the `x_y` page crashed (500) | Built |
| Unreleased | Not yet | Built |
| 9.85 | | Built |
| 9.86 broken row
"""


def test_rows_become_versions_newest_first_and_bad_rows_are_skipped():
    entries = news.parse(README, {"9.84": "2026-12-22"})
    assert [(e["version"], e["date"], len(e["items"])) for e in entries] == [("0.9.84", "2026-12-22", 2), ("0.9.9", None, 1)]
    first = entries[0]["items"][0]
    assert first == {"title": "The website in French",
                     "text": "The website in French: every page, city/web/i18n.py and more"}


def test_members_get_the_subjects_without_the_internals():
    entries = news.for_members(news.parse(README))
    assert entries[0]["items"] == [{"title": "The website in French", "text": "The website in French"}]
    assert "i18n.py" not in json.dumps(entries) and "x_y" not in json.dumps(entries)


def test_the_date_is_the_day_the_row_first_appeared():
    log = "@2026-12-20\n+| 9.9 | One | Built |\n@2026-12-21\n-| 9.9 | One | Built |\n+| 9.9 | One, reworded | Built |\n+| 9.10 | Two | Built |\n"
    assert news.dates_from_log(log) == {"9.9": "2026-12-20", "9.10": "2026-12-21"}


def test_built_from_a_checkout_and_without_git(tmp_path):
    (tmp_path / "CHANGELOG.md").write_text(README)
    assert news.build(tmp_path)[0]["date"] is None
    if subprocess.run(["git", "--version"], capture_output=True).returncode:
        pytest.skip("no git")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    assert news.build(tmp_path)[0]["date"]


@pytest.fixture(autouse=True)
def entries(monkeypatch, tmp_path):
    (tmp_path / "news.json").write_text(json.dumps(news.parse(README)))
    monkeypatch.setenv("CITY_NEWS", str(tmp_path / "news.json"))
    news.news.cache_clear()
    yield
    news.news.cache_clear()


def test_a_missing_or_broken_file_is_an_empty_page(monkeypatch, tmp_path):
    for content in (None, "{", '{"a": 1}'):
        path = tmp_path / "n.json"
        if content is not None:
            path.write_text(content)
        monkeypatch.setenv("CITY_NEWS", str(path))
        news.news.cache_clear()
        assert news.news() == [] and news.latest() == ""
    news.news.cache_clear()


@needs_pg
def test_the_page_and_its_dot(city9):  # noqa: F811
    dot = 'class="news-dot"'
    assert dot in city9.get("/city/projects").text
    page = city9.get("/city/news")
    assert page.status_code == 200 and dot not in page.text
    assert "0.9.84" in page.text and "city/web/i18n.py and more" in page.text and "whole phase" not in page.text
    assert dot not in city9.get("/city/projects").text          # seen, until a newer version
    city9.app.app.state.inner.state.templates.env.globals["news_version"] = "0.9.99"
    assert dot in city9.get("/city/projects").text


@needs_pg
def test_members_see_the_subjects_only(city9):  # noqa: F811
    from .test_members_pg import member_session

    city9.cookies.clear()
    member_session(city9)
    page = city9.get("/city/news").text
    assert "The website in French" in page and "i18n.py" not in page and "x_y" not in page


def test_the_dockerfile_builds_the_file():
    path = Path(__file__).resolve().parents[1] / "Dockerfile"
    if not path.is_file():
        pytest.skip("not in the image")
    assert "city/news.py /src > /news.json" in path.read_text() and "CITY_NEWS=/app/news.json" in path.read_text()


def test_the_real_changelog_reads_as_versions():
    path = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
    if not path.is_file():
        pytest.skip("the changelog is in the repo only")
    import tomllib
    text = path.read_text()
    entries = news.parse(text)
    assert sum(len(e["items"]) for e in entries) == len(re.findall(r"(?m)^\|\s*\d+\.\d+\s*\|", text)) >= 50
    assert entries[0]["version"] == tomllib.loads((path.parent / "pyproject.toml").read_text())["project"]["version"]
