"""Where things stand on the City map's designs that bring their own markup ("layout" in
design.json): Orbit and Isometric. Pure functions over citymap.city_view's result.

The site's Content-Security-Policy refuses inline styles, so a position is either an SVG
attribute (Orbit) or a number the design's stylesheet has a class for (Isometric).
"""

from __future__ import annotations

import math

MAX_PROJECTS = 24        # what both pictures have room for; the list below names the others
MAX_MOONS = 7            # from 8 waiting jobs on, a number
MAX_FLOORS = 8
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


def scene(view: dict, projects: list[dict], job_projects: dict[int, int]) -> dict:
    """Everything the two layouts and their shared list draw."""
    shown = [{"id": p["id"], "name": p["name"], "waiting": int(p.get("jobs_ready") or 0), "code": letter(i)}
             for i, p in enumerate(projects)]
    places = {p["id"]: i for i, p in enumerate(shown[:MAX_PROJECTS])}
    workers = []
    for i, w in enumerate(view["workers"], start=1):
        at = next((places[pid] for j in w["jobs"] if (pid := job_projects.get(j["id"])) in places), None)
        workers.append({**w, "code": str(i), "sign": sign(w), "place": at if w["working"] else None})
    return {"projects": shown, "workers": workers, "planner": view["planner"],
            "orbit": orbit(shown[:MAX_PROJECTS], workers), "iso": isometric(shown[:MAX_PROJECTS], workers)}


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
    buildings = [{**p, "x": x, "y": y, "floors": min(p["waiting"], MAX_FLOORS)}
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
