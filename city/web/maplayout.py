"""Where things stand on the City map's designs that bring their own markup ("layout" in
design.json): Orbit, Isometric, Metro and Deep sea. Pure functions over citymap.city_view's result.

The site's Content-Security-Policy refuses inline styles, so a position is either an SVG
attribute (Orbit) or a number the design's stylesheet has a class for (Isometric).
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

MAX_PROJECTS = 24        # what both pictures have room for; the list below names the others
MAX_MOONS = 7            # from 8 waiting jobs on, a number
MAX_FLOORS = 8
MAX_WINDOWS = 12         # lit windows on a building: the jobs accepted today; from 13 on, a number
GOLDEN = math.pi * (3 - math.sqrt(5))


def letter(i: int) -> str:
    """A, B, ... Z, AA, AB, ..."""
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def sign(w: dict) -> str:
    """A worker's state as one character, for the pictures: never by colour alone."""
    if w["working"]:
        return "▶"
    return {"sleeping": "z", "error": "!", "disabled": "×", "locked": "×"}.get(w["status"], "•")


def scene(view: dict, projects: list[dict], job_projects: dict[int, int], open_jobs: list[dict] | None = None,
          now: datetime | None = None, midnight: datetime | None = None) -> dict:
    """Everything the layouts and their shared list draw. open_jobs: id, title, status, project_id, updated_at.
    midnight: the start of today in the site's time zone (default: today's start in UTC)."""
    now = now or datetime.now(UTC)
    midnight = midnight or now.replace(hour=0, minute=0, second=0, microsecond=0)
    review: dict[int, int] = {}
    done: dict[int, list[int]] = {}
    for j in open_jobs or []:
        if j["status"] == "in_review":
            review[j["project_id"]] = review.get(j["project_id"], 0) + 1
        elif j["status"] == "accepted" and j.get("updated_at") and j["updated_at"] >= midnight:
            done.setdefault(j["project_id"], []).append(j["id"])
    shown = [{"id": p["id"], "name": p["name"], "waiting": int(p.get("jobs_ready") or 0), "code": letter(i),
              "review": review.get(p["id"], 0), "done": sorted(done.get(p["id"], []))}
             for i, p in enumerate(projects)]
    places = {p["id"]: i for i, p in enumerate(shown[:MAX_PROJECTS])}
    workers = []
    for i, w in enumerate(view["workers"], start=1):
        at = next((places[pid] for j in w["jobs"] if (pid := job_projects.get(j["id"])) in places), None)
        workers.append({**w, "code": str(i), "sign": sign(w), "place": at if w["working"] else None})
    return {"projects": shown, "workers": workers, "planner": view["planner"],
            "orbit": orbit(shown[:MAX_PROJECTS], workers), "iso": isometric(shown[:MAX_PROJECTS], workers),
            "metro": metro(shown[:MAX_PROJECTS], workers, open_jobs or [], now),
            "sea": deepsea(shown, workers, open_jobs or [], now)}


# ---------- Orbit ----------

SIZE = 440
CENTRE = SIZE / 2
FIRST, LAST = 58.0, 160.0      # radii of the first and last orbit
STATION = 200.0                # the docks' circle


def _xy(radius: float, angle: float) -> tuple[float, float]:
    return round(CENTRE + radius * math.cos(angle), 1), round(CENTRE + radius * math.sin(angle), 1)


def orbit(projects: list[dict], workers: list[dict]) -> dict:
    """The star in the centre, a planet per orbit, the ships' docks around them all."""
    planets: list[dict] = []
    step = (LAST - FIRST) / max(len(projects) - 1, 1)
    for i, p in enumerate(projects):
        radius = round(FIRST + step * i, 1)
        # The orbits are close to each other: of 36 directions, take the one farthest from
        # the planets already placed. Always the same for the same number of projects.
        best = max((i * GOLDEN + k * math.tau / 36 for k in range(36)), key=lambda a: min(
            (math.dist(_xy(radius, a), (q["x"], q["y"])) for q in planets), default=0.0))
        x, y = _xy(radius, best)
        moons = p["waiting"] if p["waiting"] <= MAX_MOONS else 0
        planets.append({**p, "r": radius, "x": x, "y": y, "moons": [
            (round(19 * math.cos(math.tau * m / moons), 1), round(19 * math.sin(math.tau * m / moons), 1))
            for m in range(moons)]})
    ships = []
    sides: dict[int, float] = {}
    for i, w in enumerate(workers):
        a = -math.pi / 2 + math.tau * i / max(len(workers), 1)
        dx, dy = _xy(STATION, a)
        ship = {**w, "dock_x": dx, "dock_y": dy, "x": dx, "y": dy, "trail": False}
        if w["place"] is not None:
            # Beside its planet, on the side of its dock; two ships there do not overlap.
            p = planets[w["place"]]
            beside = sum(1 for s in ships if s["trail"] and s["place"] == w["place"])
            if not beside:
                sides[w["place"]] = math.atan2(dy - p["y"], dx - p["x"])
            b = sides[w["place"]] + beside * 1.05
            ship.update(x=round(p["x"] + 32 * math.cos(b), 1), y=round(p["y"] + 32 * math.sin(b), 1), trail=True)
        ships.append(ship)
    return {"size": SIZE, "centre": CENTRE, "planets": planets, "ships": ships}


# ---------- Isometric ----------

def isometric(projects: list[dict], workers: list[dict]) -> dict:
    """A square of lots around the planner's tower, inside a road where resting workers park.
    Cells run from 0 to n + 1: 1..n are lots, the border is the road."""
    n = 3 if len(projects) <= 8 else 5
    middle = (n + 1) // 2
    lots = sorted(((x, y) for y in range(1, n + 1) for x in range(1, n + 1) if (x, y) != (middle, middle)),
                  # Nearest to the tower first, but the lots right behind it (seen as the page
                  # opens) last: it would hide them.
                  key=lambda c: (c[0] == c[1] < middle, max(abs(c[0] - middle), abs(c[1] - middle)), -c[1], -c[0]))
    buildings = [{**p, "x": x, "y": y, "floors": min(p["waiting"], MAX_FLOORS),
                  "windows": min(len(p["done"]), MAX_WINDOWS), "more": len(p["done"]) > MAX_WINDOWS,
                  "gate_dx": middle - x, "gate_dy": n + 1 - y}
                 for p, (x, y) in zip(projects, lots, strict=False)]
    end = n + 1
    parking = ([(x, end) for x in range(1, end)] + [(end, y) for y in range(n, 0, -1)]
               + [(x, 0) for x in range(n, 0, -1)] + [(0, y) for y in range(1, end)])
    cars, parked = [], 0
    beside: dict[int, int] = {}
    for w in workers:
        if w["place"] is not None and w["place"] < len(buildings):
            b = buildings[w["place"]]
            k = beside[w["place"]] = beside.get(w["place"], -1) + 1
            cars.append({**w, "x": b["x"], "y": b["y"], "side": k % 4})
        elif parked < len(parking):
            x, y = parking[parked]
            parked += 1
            cars.append({**w, "x": x, "y": y, "side": None})
    return {"n": n, "cells": n + 2, "middle": middle, "buildings": buildings, "cars": cars}


# ---------- Metro ----------

STAGES = (("ready", "Ready"), ("claimed", "Running"), ("in_review", "In review"), ("accepted", "Accepted"))
STATION_OF = {"ready": "ready", "retry": "ready", "claimed": "claimed", "in_review": "in_review", "accepted": "accepted"}
MAX_TRAINS = 4           # standing at one station; from 5 on, a number
STUCK = timedelta(days=1)
METRO_W, TOP, ROW = 440, 34, 46
STATION_X = (112, 205, 298, 391)
TRAIN_W, TRAIN_GAP = 20, 2
COLOURS = 8              # the stylesheet has one class per line colour


def metro(projects: list[dict], workers: list[dict], jobs: list[dict], now: datetime) -> dict:
    """A horizontal line per project, a station per stage; every open job is a train at its station.
    A job that has stood at its station for more than a day carries a sign ("stuck")."""
    code_of = {j["id"]: w["code"] for w in workers if w["working"] for j in w["jobs"]}
    moving = {j["id"] for w in workers if w["transmitting"] for j in w["jobs"]}
    by_project: dict[int, dict[str, list[dict]]] = {}
    for j in sorted(jobs, key=lambda j: j["id"]):
        station = STATION_OF.get(j["status"])
        if station is None:
            continue
        since = j.get("updated_at")
        stuck = bool(since and now - since > STUCK) and station != "accepted"
        by_project.setdefault(j["project_id"], {}).setdefault(station, []).append({
            "id": j["id"], "title": j["title"], "stuck": stuck, "worker": code_of.get(j["id"]),
            "moving": j["id"] in moving and station == "claimed"})
    lines = []
    for i, p in enumerate(projects):
        y = TOP + ROW * i + ROW // 2 + 6
        stations = []
        for (key, label), x in zip(STAGES, STATION_X, strict=True):
            here = by_project.get(p["id"], {}).get(key, [])
            shown = here if len(here) <= MAX_TRAINS else []
            width = len(shown) * TRAIN_W + max(len(shown) - 1, 0) * TRAIN_GAP
            trains = [{**t, "x": round(x - width / 2 + n * (TRAIN_W + TRAIN_GAP), 1)} for n, t in enumerate(shown)]
            stations.append({"key": key, "label": label, "x": x, "count": len(here), "trains": trains,
                             "number": len(here) if len(here) > MAX_TRAINS else 0,
                             "stuck": sum(1 for t in here if t["stuck"]), "jobs": here})
        lines.append({**p, "y": y, "colour": i % COLOURS, "stations": stations,
                      "stuck": sum(s["stuck"] for s in stations)})
    return {"width": METRO_W, "height": TOP + ROW * max(len(projects), 1) + 4, "top": TOP, "stage_x": STATION_X,
            "stages": [label for _, label in STAGES], "lines": lines, "train_w": TRAIN_W, "start": 62}


# ---------- Deep sea ----------

SEA_W, SEA_H = 440, 440
SEA_LEFT, SEA_RIGHT = 84.0, 432.0     # the water's room: reefs and jobs; the levels' names stand on the left
SURFACE, FLOOR = 66.0, 352.0
MAX_REEFS = 12           # columns the picture has room for; the list below names the others
MAX_PER_REEF = 12        # jobs drawn on one reef; the others are a number
JOB_W, JOB_H = 13.0, 10.0
# Waiting time (days) -> depth, linear between the marks: a job sinks a little each day it waits.
LEVELS = ((0, "today", "Today"), (1, "days", "A few days"), (7, "week", "A week"), (14, "more", "More"))
LEVEL_Y = (SURFACE, 126.0, 198.0, 262.0)
DEEPEST_DAYS, DEEPEST_Y = 30, 312.0
SEA_WAITING = ("ready", "retry", "in_review", "claimed")


def sea_depth(days: float) -> float:
    """The depth of a job that has waited this many days. Never above the surface, never below DEEPEST_Y."""
    marks = [lv[0] for lv in LEVELS]
    if days >= DEEPEST_DAYS:
        return DEEPEST_Y
    for (d0, y0), (d1, y1) in zip(zip(marks, LEVEL_Y), zip(marks[1:] + [DEEPEST_DAYS], LEVEL_Y[1:] + (DEEPEST_Y,)),
                                  strict=True):
        if days < d1:
            return round(y0 + (y1 - y0) * max(days - d0, 0) / (d1 - d0), 1)
    return DEEPEST_Y


def sea_level(days: float) -> str:
    return next(key for d, key, _ in reversed(LEVELS) if days >= d)


def sea_age(waited: timedelta) -> tuple[str, str]:
    """(short, long): '3h' on the job, '3 hours' in words (never for a hundred days or more: 99+)."""
    minutes = max(int(waited.total_seconds() // 60), 0)
    if minutes < 60:
        return f"{minutes}m", f"{minutes} min"
    if minutes < 1440:
        return f"{minutes // 60}h", f"{minutes // 60} h"
    days = minutes // 1440
    return (f"{days}d" if days < 100 else "99+"), f"{days} d"


def deepsea(projects: list[dict], workers: list[dict], jobs: list[dict], now: datetime) -> dict:
    """Seen from the side, under water. A reef per project, side by side; every open job hangs in the
    water above its reef at the depth of the time it has waited. A working worker's submarine stands
    beside its job with its lamp on; the others rest on the sea floor, a sleeping one with the time it wakes.
    The waiting time counts from created_at (the time the job was filed), so a retry, a handoff or a review
    does not make an old job look new; updated_at is only the fallback when created_at is missing."""
    reefs_in = projects[:MAX_REEFS]
    width = (SEA_RIGHT - SEA_LEFT) / max(len(reefs_in), 1)
    slots = max(1, min(4, int(width // (JOB_W + 1))))
    index = {p["id"]: i for i, p in enumerate(reefs_in)}
    by_reef: dict[int, list[dict]] = {}
    for j in sorted(jobs, key=lambda j: j["id"]):
        i = index.get(j["project_id"])
        if j["status"] not in SEA_WAITING or i is None:
            continue
        since = j.get("created_at") or j.get("updated_at")
        waited = max(now - since, timedelta(0)) if since else timedelta(0)
        days = waited.total_seconds() / 86400
        short, words = sea_age(waited)
        by_reef.setdefault(i, []).append({"id": j["id"], "title": j["title"], "status": j["status"], "y": sea_depth(days),
                                          "level": sea_level(days), "age": short, "age_words": words,
                                          "running": j["status"] == "claimed"})
    reefs = []
    spot: dict[int, tuple[float, float]] = {}
    for i, p in enumerate(reefs_in):
        left = SEA_LEFT + width * i
        mine = by_reef.get(i, [])
        # The deepest first: where two would touch, the shallower one moves up, so the bottom stays true.
        top = [DEEPEST_Y + JOB_H + 2] * slots
        for j in sorted(mine, key=lambda j: -j["y"])[:MAX_PER_REEF]:
            s = max(range(slots), key=lambda n: (min(j["y"], top[n] - JOB_H - 2), -n))
            if min(j["y"], top[s] - JOB_H - 2) < SURFACE:
                continue                  # no room left below the surface: it stays in the list as a number
            j["y"] = round(min(j["y"], top[s] - JOB_H - 2), 1)
            top[s] = j["y"]
            j["x"] = round(left + (width - slots * (JOB_W + 1)) / 2 + s * (JOB_W + 1) + (JOB_W + 1) / 2, 1)
            j["drawn"] = True
            spot[j["id"]] = (j["x"], j["y"])
        shown = [j for j in mine if j.get("drawn")]
        reefs.append({**p, "x": round(left + width / 2, 1), "left": round(left, 1), "width": round(width, 1),
                      "jobs": shown, "more": len(mine) - len(shown), "all": mine,
                      "deepest": max((j["level"] for j in mine), key=lambda k: [lv[1] for lv in LEVELS].index(k),
                                     default=None)})
    subs, rest = [], []
    for w in workers:
        job = next((j["id"] for j in w["jobs"] if j["id"] in spot), None) if w["working"] else None
        (subs if job is not None else rest).append((w, job))
    out, taken = [], {}
    for w, job in subs:
        x, y = spot[job]
        k = taken[job] = taken.get(job, -1) + 1
        out.append({**w, "job": job, "x": round(min(x + JOB_W / 2 + 15 + 26 * k, SEA_W - 16), 1), "y": y, "floor": False})
    step = (SEA_RIGHT - SEA_LEFT) / max(len(rest), 1)
    for n, (w, _) in enumerate(rest):
        sleep = w.get("sleep")
        wake = None
        if sleep:
            at = sleep["at"]
            wake = {"time": f"{'~' if sleep['check'] else ''}{at:%H:%M}", "date": "" if at.date() == now.date() else f"{at:%m-%d}"}
        out.append({**w, "job": None, "x": round(SEA_LEFT + step * (n + .5), 1), "y": 388.0, "floor": True, "wake": wake})
    return {"w": SEA_W, "h": SEA_H, "left": SEA_LEFT, "right": SEA_RIGHT, "surface": SURFACE, "floor": FLOOR,
            "levels": [{"key": key, "label": label, "y": y} for (_, key, label), y in zip(LEVELS, LEVEL_Y, strict=True)],
            "reefs": reefs, "subs": out, "job_w": JOB_W, "job_h": JOB_H,
            "unplaced": max(len(projects) - len(reefs_in), 0)}
