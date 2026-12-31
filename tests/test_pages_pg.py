"""The pages as the admin gets them (against PostgreSQL): what each one must show, read from the
answer and never from the template's source."""

import re
import socket

import pytest

from .conftest import needs_pg
from .test_phase4_pg import admin_session, city, ready_project  # noqa: F401  (city: the fixture)

pytestmark = needs_pg


@pytest.fixture
def csrf(city):  # noqa: F811
    return admin_session(city)


def fields(page: str) -> set[str]:
    return set(re.findall(r'name="([\w-]+)"', page))


def test_every_page_of_the_menu_opens(city, csrf):  # noqa: F811
    menu = re.search(r'<nav aria-label="Main">(.*?)</nav>', city.get("/city/").text, re.S)[1]
    links = set(re.findall(r'href="(/city/[^"#]*)"', menu))
    assert {"/city/schedule", "/city/jobs", "/city/security", "/city/accounts"} <= links
    for link in links:
        assert city.get(link).status_code == 200, link


def test_the_planner_page_has_its_keys_its_voice_and_the_audit_form(city, csrf):  # noqa: F811
    with socket.socket(socket.AF_UNIX) as terminal:             # the planner is up when its socket is there
        terminal.bind(city.settings.planner_socket)
        page = city.get("/city/planner").text
    for control in ("voice-start", "voice-language", "voice-transcript", "voice-send", "voice-clear"):
        assert f'id="{control}"' in page, control
    assert {"pageup", "pagedown", "latest"} <= set(re.findall(r'data-key="(\w+)"', page))          # reading back on a phone
    assert "termkeys" in page and 'value="fr-FR"' in page and "Voice input needs Chrome, Edge or Safari." in page
    for script in re.findall(r'<script src="([^"]+)"', page):
        assert city.get(script).status_code == 200, script
    assert {"planner-keys.js", "planner-voice.js"} <= {s.split("/")[-1].split("?")[0] for s in re.findall(r'src="([^"]+\.js[^"]*)"', page)}
    form = re.search(r'<form[^>]*action="/city/planner/audit".*?</form>', page, re.S)[0]
    assert {"days", "areas", "floor", "enabled", "csrf"} <= fields(form)


def test_the_security_page_counts_the_phones_and_clears_the_settings_changes(city, csrf):  # noqa: F811
    city.call(city.records.state_set, "settings_changes", {"entries": [
        {"at": "2026-12-23T10:00:00+00:00", "level": "info", "message": "changed",
         "values": {"max_running": {"old": 4, "new": 5}}}]})
    page = city.get("/city/security").text
    assert "No phone registered yet" in page and "max_running" in page
    r = city.post("/city/security/settings-changes/clear", data={"csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    assert "/security/settings-changes/clear" not in city.get("/city/security").text


def test_an_idea_waits_under_ideas_for_you(city, csrf):  # noqa: F811
    pid = ready_project(city)
    idea = city.call(city.records.job_create, pid, "Idea: a lighthouse", "g", capability="research", kind="idea")
    assert city.call(city.records.ideas_to_decide_count) == 0                  # not written yet
    city.call(city.records._exec, "UPDATE jobs SET status = 'in_review' WHERE id = %s", (idea,))
    assert city.call(city.records.ideas_to_decide_count) == 1
    assert "Idea: a lighthouse" in city.get("/city/jobs?status=ideas").text
    tile = re.search(r'<a[^>]*href="/city/jobs\?status=ideas"[^>]*>.*?</a>', city.get("/city/live").text, re.S)[0]
    assert "1" in tile and "Ideas for you" in tile


def test_the_map_s_designs_are_buttons_that_a_refresh_does_not_close(city, csrf):  # noqa: F811
    from city.web.map_designs import discover

    page = city.get("/city/").text
    live = city.get("/city/live").text
    assert "<select" not in live and 'data-design="classic"' in live
    offered = set(re.findall(r'data-map-design="([\w-]+)"', page))
    assert offered == {d["slug"] for d in discover()}
