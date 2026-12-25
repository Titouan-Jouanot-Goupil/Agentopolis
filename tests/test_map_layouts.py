"""The City map's designs with their own markup: Orbit, Isometric, Metro and Deep sea."""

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


@pytest.mark.parametrize("layout", ["orbit", "isometric", "metro", "deepsea"])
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


@pytest.mark.parametrize("days,level", [(0, "today"), (0.99, "today"), (1, "days"), (6.9, "days"), (7, "week"),
                                        (13.9, "week"), (14, "more"), (400, "more")])
def test_deepsea_levels(days, level):
    assert maplayout.sea_level(days) == level


def test_deepsea_depth_grows_with_waiting_and_matches_the_marks():
    ys = [maplayout.sea_depth(d / 4) for d in range(0, 160)]
    assert ys == sorted(ys) and ys[0] == maplayout.SURFACE and ys[-1] == maplayout.DEEPEST_Y
    for (days, _key, _label), y in zip(maplayout.LEVELS, maplayout.LEVEL_Y, strict=True):
        assert maplayout.sea_depth(days) == y


def test_deepsea_jobs_subs_and_signs():
    m = scene()
    sea = m["sea"]
    jobs = {j["id"]: j for r in sea["reefs"] for j in r["all"]}
    assert jobs[7]["level"] == "today" and jobs[8]["level"] == "days" and jobs[8]["age"] == "2d"
    assert jobs[8]["y"] > jobs[9]["y"] - 0.1 and 11 not in jobs            # older is deeper; waiting_input has no place
    sub = next(s for s in sea["subs"] if s["slug"] == "busy")
    assert sub["job"] == 7 and not sub["floor"] and abs(sub["y"] - jobs[7]["y"]) < 0.1 and sub["x"] > jobs[7]["x"]
    floor = {s["slug"]: s for s in sea["subs"] if s["floor"]}
    assert set(floor) == {"asleep", "checking", "idle", "broken", "off"}
    assert floor["asleep"]["wake"] == {"time": "06:00", "date": "12-23"}
    assert floor["checking"]["wake"] == {"time": "~14:00", "date": ""}
    page = render("deepsea", m)
    assert "sea-lamp is-on" in page and page.count("sea-lamp is-on") == 1 and "sea-warn" in page
    assert "2 d" in page and "A few days" in page and "Today" in page and "A week" in page and "More" in page


@pytest.mark.parametrize("n", [0, 1, 4, 12, 30])
def test_deepsea_nothing_overlaps_and_stays_inside(n):
    sea = scene(n)["sea"]
    assert len(sea["reefs"]) == min(n, maplayout.MAX_REEFS)
    for r in sea["reefs"]:
        pts = [(j["x"], j["y"]) for j in r["jobs"]]
        for i, a in enumerate(pts):
            assert all(abs(a[0] - b[0]) >= maplayout.JOB_W or abs(a[1] - b[1]) >= maplayout.JOB_H for b in pts[:i])
            assert r["left"] <= a[0] - maplayout.JOB_W / 2 and a[0] + maplayout.JOB_W / 2 <= r["left"] + r["width"] + 0.1
            assert maplayout.SURFACE - 6 <= a[1] <= maplayout.DEEPEST_Y
    for s in sea["subs"]:
        assert 0 <= s["x"] <= sea["w"] and 0 <= s["y"] <= sea["h"]


def test_deepsea_many_jobs_in_one_reef_are_a_number_but_all_stay_in_the_list():
    many = [{"id": i, "title": f"J{i}", "status": "ready", "project_id": 100, "updated_at": NOW - timedelta(days=i)}
            for i in range(1, 31)]
    view = citymap.city_view({"age_s": 1, "services": {}, "jobs": {}}, WORKERS, {}, nowdt=NOW)
    reef = maplayout.scene(view, projects(1), {}, many, NOW)["sea"]["reefs"][0]
    assert len(reef["jobs"]) == maplayout.MAX_PER_REEF and reef["more"] == 30 - maplayout.MAX_PER_REEF and len(reef["all"]) == 30
    assert render("deepsea", maplayout.scene(view, projects(1), {}, many, NOW)).count("#30 J30") >= 1


def test_deepsea_motion_stops_dark_mode_and_a_phone():
    css = (DESIGNS_DIR / "deepsea/design.css").read_text()
    assert "html.animations-off" in css and "prefers-reduced-motion" in css and "prefers-color-scheme: dark" in css
    assert maplayout.SEA_W <= 440 and "max-width: 44rem" in css and "width: 100%" in css
    assert "deepsea-rise" in css and "deepsea-sway" in css


def _sea(jobs, n=1, workers=None):
    view = citymap.city_view({"age_s": 1, "services": {}, "jobs": {}}, workers or WORKERS, {}, nowdt=NOW)
    return maplayout.scene(view, projects(n), {}, jobs, NOW)["sea"]


def test_deepsea_a_new_job_floats_at_the_surface():
    job = {"id": 1, "title": "New", "status": "ready", "project_id": 100, "updated_at": NOW}
    reef = _sea([job])["reefs"][0]
    assert [j["y"] for j in reef["jobs"]] == [maplayout.SURFACE] and reef["more"] == 0


def test_deepsea_a_job_just_claimed_has_its_submarine_beside_it():
    job = {"id": 7, "title": "Now", "status": "claimed", "project_id": 100, "updated_at": NOW}
    view = citymap.city_view({"age_s": 1, "services": {}, "jobs": {"7": {"worker": "busy"}}}, WORKERS, {7: ("Now", "")}, nowdt=NOW)
    sea = maplayout.scene(view, projects(1), {7: 100}, [job], NOW)["sea"]
    sub = next(s for s in sea["subs"] if s["slug"] == "busy")
    assert sub["job"] == 7 and sub["floor"] is False and sub["y"] == maplayout.SURFACE


def test_deepsea_stacking_never_pushes_a_job_above_the_water():
    jobs = [{"id": i, "title": f"N{i}", "status": "ready", "project_id": 100, "updated_at": NOW} for i in range(1, 7)]
    reef = _sea(jobs)["reefs"][0]
    assert reef["jobs"] and all(j["y"] >= maplayout.SURFACE for j in reef["jobs"])
    assert len(reef["jobs"]) + reef["more"] == 6 and reef["more"] > 0 and len(reef["all"]) == 6


def test_deepsea_waiting_counts_from_the_filing_not_the_last_update():
    job = {"id": 1, "title": "Old", "status": "retry", "project_id": 100, "updated_at": NOW,
           "created_at": NOW - timedelta(days=8)}
    j = _sea([job])["reefs"][0]["all"][0]
    assert j["level"] == "week" and j["age"] == "8d"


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
