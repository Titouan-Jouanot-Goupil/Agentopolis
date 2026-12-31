"""The layout check (city/tester/layout.py): its analysis, its wiring, the page handover."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from city.tester import layout, scanners
from city.tester.run import TestRun

from .conftest import needs_pg
from .test_phase4_pg import admin_session, city  # noqa: F401  (fixture)


def item(page="/jobs", screen="360x740", width=360, **over):
    return {"page": page, "screen": screen, "width": width, "scroll": width, "wide": [], "cut": [], "taps": [],
            "small": [], "help": [], **over}


def test_a_clean_page_has_no_problem():
    assert layout.problems([item(), item(width=1280, screen="1280x800", taps=[["button", 30]])]) == []


def test_one_finding_per_page_and_problem_with_all_its_screens():
    found = layout.problems([
        item(scroll=512, wide=[["table.stack", 512]]),
        item(screen="390x844", width=390, scroll=512, wide=[["table.stack", 512]]),
        item(taps=[["button.link", 30]], small=[["small", 10.5]], help=[[30, 18]], cut=["span.name"]),
        item(page="/usage", error="TimeoutError: x"),
    ])
    assert [(k, s) for k, s, _, _ in found] == [
        ("cut:/jobs", "low"), ("help:/jobs", "low"), ("overflow:/jobs", "medium"), ("tap:/jobs", "low"),
        ("text:/jobs", "low"), ("error:/usage", "medium")]
    _, _, title, detail = found[2]
    assert title == "/jobs is wider than the screen at 360x740, 390x844"
    assert detail == "table.stack ends at 512 px of 360; table.stack ends at 512 px of 390"


class Records:
    def __init__(self, answer):
        self.state, self.answer = {}, answer

    async def state_set(self, key, value):
        self.state[key] = value
        if key == layout.REQUEST_KEY:
            self.state[layout.PAGES_KEY] = self.answer       # the website

    async def state_get(self, key):
        return self.state.get(key)

    async def state_delete(self, key):
        self.state.pop(key, None)


@pytest.mark.parametrize("works", [True, False])
def test_the_browser_gets_files_and_no_network(tmp_path, monkeypatch, works):
    records = Records({"base": "/city", "pages": [{"name": "/jobs", "html": "<html>é"}]})
    monkeypatch.setattr(layout, "SHOTS", tmp_path / "layout")
    (tmp_path / "layout" / "3" / "out").mkdir(parents=True)                       # the previous run
    seen = {}

    async def docker(cmd, **kwargs):
        if cmd[:2] == ["docker", "run"]:
            seen["cmd"] = cmd
            folder = tmp_path / "layout" / "7"
            seen["pages"] = json.loads((folder / "in" / "pages.json").read_text())
            assert (folder / "in" / "pages" / "0.html").read_text(encoding="utf-8") == "<html>é"
            assert (folder / "in" / "static" / "city.css").is_file()
            if works:
                (folder / "out" / "results.json").write_text(json.dumps([item(scroll=500, shot="00-360.jpg")]))
        return 0, ""

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(scanners, "run_cmd", docker)
    monkeypatch.setattr(layout.asyncio, "sleep", no_wait)
    run = TestRun(records, "layout", "test")
    run.run_id = 7
    result = asyncio.run(layout.check(SimpleNamespace(records=records), run))
    assert seen["cmd"][seen["cmd"].index("--network") + 1] == "none" and "--read-only" in seen["cmd"]
    assert seen["cmd"][-2:] == [scanners.LAYOUT, "/in/layout_browser.py"]
    assert seen["pages"] == {"base": "/city", "pages": [{"name": "/jobs", "file": "0.html"}]}
    assert records.state == {}                                                   # nothing left behind
    assert [p.name for p in (tmp_path / "layout").iterdir()] == ["7"]
    if works:
        assert result is None and run.findings[0].key == "overflow:/jobs"
        assert run.summary["shots"] == ["00-360.jpg /jobs"] and not (tmp_path / "layout" / "7" / "in").exists()
    else:
        assert result == "failed" and "no results" in run.summary["error"]


def test_the_browser_script_is_valid_and_ships_with_the_city():
    source = Path(layout.__file__).with_name("layout_browser.py").read_text()
    compile(source, "layout_browser.py", "exec")


@needs_pg
def test_the_website_hands_over_its_pages_and_shows_the_shots(city, tmp_path, monkeypatch):  # noqa: F811
    from city.web import pagecheck
    from city.web.routes import security

    admin_session(city)
    app = city.app
    answer = city.call(pagecheck.snapshot, app, app.app.state.inner)
    names = [p["name"] for p in answer["pages"]]
    assert {"/", "/jobs", "/security", "/usage", "/guest", "sign-in"} <= set(names) and answer["base"] == "/city"
    html = {p["name"]: p["html"] for p in answer["pages"]}
    assert 'name="password"' in html["sign-in"] and 'name="password"' not in html["/"]
    monkeypatch.setattr(security, "SHOTS", tmp_path)
    (tmp_path / "5" / "out").mkdir(parents=True)
    (tmp_path / "5" / "out" / "00-360.jpg").write_bytes(b"jpeg")
    assert city.get("/city/security/tests/5/shots/00-360.jpg").content == b"jpeg"
    assert city.get("/city/security/tests/5/shots/results.json").status_code == 404
    assert city.get("/city/security/tests/6/shots/00-360.jpg").status_code == 404
    city.cookies.clear()
    assert city.get("/city/security/tests/5/shots/00-360.jpg", follow_redirects=False).status_code == 303


@needs_pg
def test_every_test_can_be_queued_and_recorded(city):  # noqa: F811
    from city.tester.service import KINDS

    for kind in KINDS:
        assert city.call(city.records.stask_create, kind, "test", {}), kind
        assert city.call(city.records.test_start, kind, "test"), kind


def test_header_parts_on_top_of_each_other_are_found():
    found = layout.problems([item(width=1536, screen="1536x864", over=["a over button.link"])])
    assert [(k, s) for k, s, *_ in found] == [("over:" + item()["page"], "medium")]
