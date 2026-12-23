"""The City map's designs with their own markup: Orbit, Isometric and Metro."""

import json
import math
import re
import time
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


def open_jobs(n=4):
    old = NOW - timedelta(days=2)
    rows = [(7, "Do it", "claimed", 102, NOW), (8, "Wait", "ready", 102, old), (9, "Retry", "retry", 102, NOW),
            (10, "Look", "in_review", 102, old), (11, "Question", "waiting_input", 102, old)]
    rows += [(20 + k, f"Many {k}", "ready", 103, NOW) for k in range(6)]
    return [{"id": i, "title": t, "status": s, "project_id": p, "updated_at": u} for i, t, s, p, u in rows]


def scene(n=4, **kw):
    live = {"age_s": 1, "services": {"planner": {"state": "running", "health": "healthy"}},
            "jobs": {"7": {"worker": "busy"}}}
    view = citymap.city_view(live, WORKERS, {7: ("Do it", "")}, nowdt=NOW)
    return maplayout.scene(view, projects(n, **kw), {7: 102}, open_jobs(), NOW)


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


@pytest.mark.parametrize("layout", ["orbit", "isometric", "metro"])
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
    """Text only: a stylesheet and a browser script, which nothing in the suite runs."""
    css = (DESIGNS_DIR / "isometric/design.css").read_text()
    assert "html.animations-off" in css and "transition: none" in css
    base = Path(HERE / "static/city.css").read_text()
    assert "html.animations-off *" in base and "animation: none !important" in base
    js = Path(HERE / "static/city-map.js").read_text()
    assert "--turn" in js and "data-map-turn" in js and "applyView();" in js and "ArrowLeft" in js


def test_metro_lines_stations_and_trains():
    t = scene()["metro"]
    line = next(l for l in t["lines"] if l["id"] == 102)
    ready, running, review, accepted = line["stations"]
    assert [x["count"] for x in line["stations"]] == [2, 1, 1, 0]        # retry joins ready; waiting_input has no station
    assert running["trains"][0]["worker"] == "1" and not running["trains"][0]["moving"]   # the worker is not transmitting
    assert [j["stuck"] for j in ready["jobs"]] == [True, False] and review["stuck"] == 1 and line["stuck"] == 2
    many = next(l for l in t["lines"] if l["id"] == 103)["stations"][0]
    assert many["number"] == 6 and many["trains"] == []                  # more than 4: a number
    assert line["code"] == "C" and len({l["y"] for l in t["lines"]}) == len(t["lines"])
    xs = [x["x"] for x in ready["trains"]]
    assert xs == sorted(xs) and xs[1] - xs[0] >= maplayout.TRAIN_W


def test_metro_a_train_moves_only_while_its_worker_transmits():
    live = {"age_s": 1, "services": {"planner": {"state": "running", "health": "healthy"}},
            "jobs": {"7": {"worker": "busy", "moved_at": time.time()}}}
    view = citymap.city_view(live, WORKERS, {7: ("Do it", "")}, nowdt=NOW)
    assert view["workers"][0]["transmitting"]
    t = maplayout.scene(view, projects(4), {7: 102}, open_jobs(), NOW)["metro"]
    page = render("metro", maplayout.scene(view, projects(4), {7: 102}, open_jobs(), NOW))
    assert next(l for l in t["lines"] if l["id"] == 102)["stations"][1]["trains"][0]["moving"]
    assert page.count("metro-car is-moving") == 1 and "▶1" in page
    assert "1d+" in page and "more than a day here" in page and "metro-many" in page
    assert "metro-car is-moving" not in render("metro", scene())


def test_metro_motion_stops_and_fits_a_phone():
    """Text only; the layout check (city-tester layout) measures the pages in a real browser."""
    css = (DESIGNS_DIR / "metro/design.css").read_text()
    assert "html.animations-off" in css and "prefers-reduced-motion" in css
    assert maplayout.METRO_W <= 440 and "max-width: 44rem" in css and "width: 100%" in css   # a viewBox scales to 360 px


def test_metro_accepted_station_shows_recent_jobs_never_as_stuck():
    jobs = [{"id": 1, "title": "Old", "status": "accepted", "project_id": 100, "updated_at": NOW - timedelta(days=3)}]
    view = citymap.city_view({"age_s": 1, "services": {}, "jobs": {}}, WORKERS, {}, nowdt=NOW)
    line = maplayout.scene(view, projects(1), {}, jobs, NOW)["metro"]["lines"][0]
    assert line["stations"][3]["count"] == 1 and line["stations"][3]["stuck"] == 0 and line["stuck"] == 0


def _work_scene(accepted, midnight=None):
    live = {"age_s": 1, "services": {"planner": {"state": "running", "health": "healthy"}}, "jobs": {}}
    view = citymap.city_view(live, WORKERS, {}, nowdt=NOW)
    jobs = [{"id": 1, "title": "R", "status": "in_review", "project_id": 100, "updated_at": NOW},
            {"id": 2, "title": "R2", "status": "in_review", "project_id": 100, "updated_at": NOW}]
    jobs += [{"id": 10 + k, "title": "A", "status": "accepted", "project_id": 100, "updated_at": u}
             for k, u in enumerate(accepted)]
    return maplayout.scene(view, projects(2), {}, jobs, NOW, midnight)


def test_a_crane_per_building_in_review_and_a_lit_window_per_job_accepted_today():
    midnight = NOW.replace(hour=0)
    m = _work_scene([NOW, NOW - timedelta(hours=11), NOW - timedelta(hours=13)], midnight)
    a, b = m["iso"]["buildings"][:2]
    assert (a["review"], len(a["done"]), a["windows"], a["more"]) == (2, 2, 2, False)
    assert (b["review"], b["windows"]) == (0, 0)
    page = render("isometric", m)
    assert page.count('class="iso-mast"') == 1 and "⚙2" in page
    assert "in review (a crane on the roof): 2" in page and "accepted today (lit windows, and a truck for each new one): 2" in page
    assert "style=" not in page


def test_windows_stop_at_twelve_then_a_number_and_go_out_at_midnight():
    m = _work_scene([NOW] * 15)
    a = m["iso"]["buildings"][0]
    assert (a["windows"], a["more"]) == (12, True) and "✦15" in render("isometric", m)
    later = maplayout.scene(citymap.city_view({"age_s": 1, "services": {}, "jobs": {}}, WORKERS, {}, nowdt=NOW),
                            projects(1), {}, [{"id": 1, "title": "A", "status": "accepted", "project_id": 100,
                                               "updated_at": NOW}], NOW, NOW + timedelta(hours=1))
    assert later["iso"]["buildings"][0]["windows"] == 0


def test_the_truck_is_a_script_matter_and_is_hidden_when_animations_are_off():
    css = (DESIGNS_DIR / "isometric/design.css").read_text()
    js = (HERE / "static/city-map.js").read_text()
    page = render("isometric", _work_scene([NOW]))
    assert 'id="iso-truck-template"' in page and 'data-done="10"' in page and "data-gate-dx" in page
    assert 'html.animations-off .city-scene[data-design="isometric"] .iso-truck { display: none; }' in css
    assert "doneKnown" in js and "animations-off" in js


def test_lit_windows_fit_the_narrow_east_and_west_faces():
    css = (DESIGNS_DIR / "isometric/design.css").read_text()
    assert ('.iso-block > .iso-east > .iso-lights, .city-scene[data-design="isometric"] .iso-block > .iso-west > .iso-lights'
            ' { grid-template-columns: repeat(2, minmax(0, 1fr)); grid-template-rows: repeat(6, minmax(0, 1fr)); }') in css
    assert "inset: 1px" in css and "gap: 1px" in css and "min-width" not in css.split(".iso-lights")[1]


def test_the_truck_forgets_the_ids_while_another_design_is_shown_and_uses_the_street():
    js = (HERE / "static/city-map.js").read_text()
    assert "doneKnown = false;" in js and "seenDone.clear();" in js and "trucks.length = 0;" in js
    assert js.index("doneKnown = false;") < js.index('querySelectorAll(".iso-building[data-project]").forEach')
    assert "translate(calc(var(--cell) * .5), 0)" in (DESIGNS_DIR / "isometric/design.css").read_text()


def test_the_list_names_the_truck_in_french_too():
    fr = json.loads((HERE / "locales/fr.json").read_text())["strings"]
    assert "accepted today (lit windows, and a truck for each new one): {n}" in fr
