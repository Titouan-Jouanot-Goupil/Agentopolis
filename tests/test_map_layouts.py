"""The City map's designs with their own markup: Orbit and Isometric."""

import math
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jinja2
import pytest

from city.web import citymap, i18n, maplayout
from city.web.app import HERE
from city.web.map_designs import DESIGNS_DIR, discover

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def projects(n, waiting=lambda i: i):
    return [{"id": 100 + i, "name": f"project-{i}", "jobs_ready": waiting(i)} for i in range(n)]


def worker(slug, status="idle", **over):
    return {"slug": slug, "name": slug, "status": status, "cost_class": "free", "running": 0, "max_running": 1,
            "capabilities": [], "status_since": NOW - timedelta(hours=6), **over}


WORKERS = [worker("busy", "working", running=1),
           worker("asleep", "sleeping", available_at=NOW + timedelta(hours=18)),
           worker("checking", "sleeping", available_at=NOW + timedelta(hours=2), wake_check=True),
           worker("idle"), worker("broken", "error", last_error="x"), worker("off", "disabled")]


def scene(n=4, **kw):
    live = {"age_s": 1, "services": {"planner": {"state": "running", "health": "healthy"}},
            "jobs": {"7": {"worker": "busy"}}}
    view = citymap.city_view(live, WORKERS, {7: ("Do it", "")}, nowdt=NOW)
    return maplayout.scene(view, projects(n, **kw), {7: 102})


def render(layout, m, language="en"):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(HERE / "templates"), autoescape=True)
    i18n.install(env)
    env.globals["base_path"] = "/city"
    return env.get_template(f"partials/map_layouts/{layout}.html").render(m=m)


def test_both_are_offered_and_only_known_layouts_are(tmp_path):
    found = {d["slug"]: d["layout"] for d in discover()}
    assert found["orbit"] == "orbit" and found["isometric"] == "isometric" and found["classic"] == ""
    folder = tmp_path / "bad"
    folder.mkdir()
    (folder / "design.css").write_text("")
    (folder / "design.json").write_text('{"name": "Bad", "layout": "../../base"}')
    assert discover(tmp_path) == []


def test_the_sleep_ring_and_the_next_check():
    m = scene()
    asleep, checking = (next(w for w in m["workers"] if w["slug"] == s) for s in ("asleep", "checking"))
    assert (asleep["sleep"]["share"], asleep["sleep"]["check"]) == (25, False)
    assert checking["sleep"]["check"] and "next check" in checking["word"] and "until" not in checking["word"]
    assert "2026-12-23 06:00 UTC" in asleep["word"]             # another day: with its date
    page = render("orbit", m)
    assert 'stroke-dasharray="25 100"' in page and page.count("orbit-ring is-check") == 1


@pytest.mark.parametrize("n", [0, 1, 8, 12, 24, 40])
def test_nothing_overlaps_and_all_stay_in_the_picture(n):
    o = scene(n)["orbit"]
    assert len(o["planets"]) == min(n, maplayout.MAX_PROJECTS)
    spots = [(p["x"], p["y"]) for p in o["planets"]]
    for i, a in enumerate(spots):
        assert math.dist(a, (220, 220)) > 34 + 13
        assert all(math.dist(a, b) >= 26 for b in spots[:i]), n
    for s in o["ships"]:
        assert 15 <= s["x"] <= 425 and 15 <= s["y"] <= 425


def test_moons_up_to_seven_then_a_number():
    planets = scene(10)["orbit"]["planets"]
    assert [len(p["moons"]) for p in planets] == [0, 1, 2, 3, 4, 5, 6, 7, 0, 0]
    assert render("orbit", scene(10)).count("orbit-count") == 2


def test_a_working_ship_flies_to_its_project_and_the_others_dock():
    m = scene()
    ship = next(s for s in m["orbit"]["ships"] if s["slug"] == "busy")
    planet = next(p for p in m["orbit"]["planets"] if p["id"] == 102)
    assert ship["trail"] and math.dist((ship["x"], ship["y"]), (planet["x"], planet["y"])) < 40
    assert sum(s["trail"] for s in m["orbit"]["ships"]) == 1


@pytest.mark.parametrize("n", [0, 3, 8, 9, 24, 40])
def test_the_isometric_lots(n):
    iso = scene(n)["iso"]
    lots = [(b["x"], b["y"]) for b in iso["buildings"]]
    assert len(set(lots)) == len(lots) == min(n, maplayout.MAX_PROJECTS)
    assert (iso["middle"], iso["middle"]) not in lots and all(1 <= v <= iso["n"] for lot in lots for v in lot)
    parked = [(c["x"], c["y"]) for c in iso["cars"] if c["side"] is None]
    assert len(set(parked)) == len(parked) and not set(parked) & set(lots)
    # Every position and height has its class in the stylesheet.
    css = (DESIGNS_DIR / "isometric/design.css").read_text()
    page = render("isometric", scene(n))
    for name in set(re.findall(r"\b(i[xyh]\d+|iside\d|iso-n\d)\b", page)):
        assert re.search(rf"\.{name}\b", css), name


@pytest.mark.parametrize("layout", ["orbit", "isometric"])
def test_everything_is_a_labelled_link_and_said_in_words(layout):
    m = scene()
    page = render(layout, m)
    picture, legend = page.split('class="map-legend"')
    for link in re.findall(r"<a [^>]*>", picture):
        assert re.search(r'aria-label="[^"]+: [^"]+"', link), link
    for text in ("project-3", "waiting jobs: 3", "working", "next check", "Do it", "disabled"):
        assert text in legend, text
    assert "style=" not in page                                  # the site's CSP refuses inline styles
    assert {w["sign"] for w in m["workers"]} == {"▶", "z", "•", "!", "×"}


def test_motion_can_be_stopped():
    css = (DESIGNS_DIR / "isometric/design.css").read_text()
    assert "html.animations-off" in css and "transition: none" in css
    base = Path(HERE / "static/city.css").read_text()
    assert "html.animations-off *" in base and "animation: none !important" in base
    js = Path(HERE / "static/city-map.js").read_text()
    assert "--turn" in js and "data-map-turn" in js and "applyView();" in js and "ArrowLeft" in js
