"""The City page's view of the live snapshot: services and workers with a colour,
a word, traffic, quiet time and the circle's layout; the banner's problems; the
24-hour charts; the task graph of a project. Pure functions, no I/O."""

from __future__ import annotations

import math
import re
import time
from datetime import UTC, datetime

from city.dispatcher.live import service_state, worker_color
from city.web.i18n import tr
from city.web.localtime import fmt_near

STALE_SECONDS = 6.0          # three missed 2-second samples: the dispatcher is not reporting
MOVED_SECONDS = 10.0         # "transmitting": data moved in the last 10 seconds
SERVICES = {
    "db": "PostgreSQL: projects, jobs, sessions",
    "web": "this website and the planner's API",
    "dispatcher": "starts and watches job containers",
    "planner": "Claude Code, the planner",
    "security": "scans, patches, backups",
    "tester": "health checks, website checks, drills",
}
ORDER = ["db", "web", "dispatcher", "ollama", "planner", "security", "tester"]


def parse_time(value) -> datetime | None:
    """Docker's times have nanoseconds; Python takes microseconds."""
    if not value or not isinstance(value, str) or value.startswith("0001-"):
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = max(int(seconds), 0)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


def rate(bps: float | None) -> str:
    n = float(bps or 0)
    for unit in ("B/s", "KB/s", "MB/s"):
        if n < 1000:
            return f"{n:.0f} {unit}" if unit == "B/s" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} GB/s"


def service_view(name: str, s: dict, now: float, stale: bool, patching: bool = False) -> dict:
    color = service_state(s)
    state, health = s.get("state"), s.get("health")
    if state == "running":
        word = {"healthy": "up", "starting": "starting", "unhealthy": "unhealthy"}.get(health, "up")
    elif s.get("restarting") or state == "restarting":
        word = "restarting"
    elif state == "missing":
        word = "missing: its container is gone"
    elif state == "exited":
        word = "killed: out of memory" if s.get("oom") else tr("stopped (exit code {code})", code=s.get("exit_code"))
    else:
        word = str(state or "unknown")
    if stale and name != "dispatcher":
        color, word = "grey", "unknown: the dispatcher is not reporting"
    moved = s.get("moved_at")
    v = {
        "name": name, "about": SERVICES.get(name, "the local model, on the CPU" if name == "ollama" else "a city service"),
        "color": color, "word": word,
        "transmitting": bool(moved and now - float(moved) <= MOVED_SECONDS and not stale),
        "rx": rate(s.get("rx_bps")), "tx": rate(s.get("tx_bps")),
        "cpu": s.get("cpu_pct"), "mem": s.get("mem"), "mem_limit": s.get("mem_limit"),
        "restarts": s.get("restarts") or 0,
        "down_for": duration(now - float(s["down_since"])) if s.get("down_since") else "",
        "down_s": now - float(s["down_since"]) if s.get("down_since") else 0,
        "health_at": parse_time(s.get("health_at")), "started_at": parse_time(s.get("started_at")),
        "patching": patching and color == "red",
    }
    if v["mem"] and v["mem_limit"]:
        v["mem_pct"] = round(100 * v["mem"] / v["mem_limit"], 1)
    return v


def worker_word(w: dict, nowdt: datetime, until: datetime | None) -> str:
    """The worker's state in words, for its card and its label."""
    status = w["status"]
    if status in ("working", "idle") and w.get("running"):
        return "working"
    if status == "idle":
        return "idle: waiting for a job"
    if status == "sleeping":
        if not until:
            return "sleeping (quota)"
        if w.get("wake_check"):                 # a back-off: no known reset, only when it asks again
            return tr("sleeping; next check {time} (quota)", time=fmt_near(until, nowdt))
        return tr("sleeping until {time} (quota)", time=fmt_near(until, nowdt))
    return "Paid: locked" if status == "locked" else status


def worker_jobs(w: dict, mine: dict, titles: dict) -> list[dict]:
    """Its running jobs, each with the last line of its log."""
    current = []
    for jid in sorted(mine, key=int):
        title, tail = titles.get(int(jid), ("", ""))
        step = next((ln.strip() for ln in reversed((tail or "").splitlines()) if ln.strip()), "")
        current.append({"id": int(jid), "title": title, "step": step[:160]})
    if not current and w.get("running_job"):
        title, _ = titles.get(w["running_job"], ("", ""))
        current.append({"id": w["running_job"], "title": title,
                        "step": tr("no container right now: preparing its workspace or collecting its branch")})
    return current


def worker_sleep(w: dict, nowdt: datetime, until: datetime | None) -> dict | None:
    """When it wakes up, and the share of its sleep already behind it."""
    if w["status"] != "sleeping" or not until:
        return None
    since = w.get("status_since")
    slept, whole = ((nowdt - since).total_seconds(), (until - since).total_seconds()) if since else (0, 0)
    return {"at": until, "check": bool(w.get("wake_check")),
            "share": round(min(max(slept / whole, 0), 1) * 100) if whole > 0 else 0}


def worker_numbers(mine: dict, now: float) -> dict:
    """Traffic, quiet time, processor and memory of its job containers together."""
    def total(key: str):
        return sum(j.get(key) or 0 for j in mine.values())

    def last(key: str) -> float | None:
        return max((float(j[key]) for j in mine.values() if j.get(key)), default=None)

    moved, output = last("moved_at"), last("output_at")
    return {"transmitting": bool(moved and now - moved <= MOVED_SECONDS),
            "rx": rate(total("rx_bps")), "tx": rate(total("tx_bps")),
            "quiet": duration(now - output) if output else "", "quiet_s": now - output if output else 0,
            "cpu": round(total("cpu_pct"), 1) if mine else None, "mem": total("mem") if mine else None}


def worker_view(w: dict, jobs: dict, titles: dict, now: float, nowdt: datetime, waiting: str | None) -> dict:
    """`jobs`: the snapshot's job containers ({job id: entry}); `titles`: {job id: (title, log tail)}."""
    mine = {jid: j for jid, j in jobs.items() if j.get("worker") == w["slug"]}
    status, running, since = w["status"], w.get("running") or 0, w.get("status_since")
    until = parse_time(w.get("available_at")) if isinstance(w.get("available_at"), str) else w.get("available_at")
    color, word = worker_color(status, running), worker_word(w, nowdt, until)
    if waiting and status == "idle" and not running:
        color, word = "amber", tr("waiting: {why}", why=waiting)
    in_state = (nowdt - since).total_seconds() if since else 0
    return {
        "slug": w["slug"], "name": w["name"], "cost_class": w["cost_class"], "status": status, "color": color,
        "word": word, "working": bool(mine), "jobs": worker_jobs(w, mine, titles),
        "sleep": worker_sleep(w, nowdt, until), **worker_numbers(mine, now),
        "in_state": duration(in_state) if since else "", "error_s": in_state if status == "error" else 0,
        "note": w.get("last_error") or "", "capabilities": w.get("capabilities") or [],
        "running": running, "max_running": w.get("max_running"),
    }


def circle(workers: list[dict], width: int = 640, height: int = 400) -> dict:
    """Positions on the circle around the planner: the first worker at the top."""
    cx, cy = width / 2, height / 2
    rx, ry = width / 2 - 90, height / 2 - 55
    n = max(len(workers), 1)
    nodes = []
    for i, w in enumerate(workers):
        a = -math.pi / 2 + 2 * math.pi * i / n
        x, y = cx + rx * math.cos(a), cy + ry * math.sin(a)
        # the spoke stops at the node's edge (radius 24) and the planner's (radius 38)
        dx, dy = x - cx, y - cy
        d = math.hypot(dx, dy) or 1
        nodes.append({**w, "x": round(x, 1), "y": round(y, 1),
                      "x1": round(cx + dx / d * 40, 1), "y1": round(cy + dy / d * 40, 1),
                      "x2": round(x - dx / d * 26, 1), "y2": round(y - dy / d * 26, 1),
                      "label_y": round(y + 42, 1) if y >= cy - 1 else round(y - 34, 1)})
    return {"width": width, "height": height, "cx": cx, "cy": cy, "nodes": nodes}


def city_view(live: dict | None, workers: list[dict], titles: dict, *, nowdt: datetime | None = None,
              ready_jobs: int = 0, claims: dict | None = None, city: dict | None = None) -> dict:
    nowdt = nowdt or datetime.now(UTC)
    now = time.time()
    live = live or {}
    stale = live.get("age_s") is None or live["age_s"] > STALE_SECONDS
    patching = bool(claims and claims.get("reason") == "patching")
    services = live.get("services") or {}
    names = sorted(set(services) | set(live.get("known") or []) | {"dispatcher"},
                   key=lambda n: (ORDER.index(n) if n in ORDER else 99, n))
    svc = []
    for name in names:
        s = services.get(name) or {"state": "missing", "health": "none"}
        v = service_view(name, s, now, stale, patching)
        if name == "dispatcher" and stale:
            v.update(color="red", word=tr("not reporting: its last live sample is {time} old", time=duration(live["age_s"]))
                     if live.get("age_s") is not None else tr("not reporting: its last live sample is missing"))
        svc.append(v)
    disp = live.get("dispatcher") or {}
    waiting = None
    if city:
        waiting = tr("the city is paused by {by}", by=city.get("by"))
    elif claims:
        waiting = {"patching": tr("the city is patching its images"),
                   "testing": tr("the tester holds the queue")}.get(claims.get("reason"), tr("job claims are paused"))
    elif disp.get("waiting_memory") and ready_jobs:
        waiting = tr("free memory for a job")
    jobs = {} if stale else (live.get("jobs") or {})
    wv = [worker_view(w, jobs, titles, now, nowdt, waiting) for w in workers if w["status"] != "removed"]
    planner = next((s for s in svc if s["name"] == "planner"), None)
    return {"services": svc, "workers": wv, "circle": circle(wv), "planner": planner, "stale": stale,
            "age": duration(live.get("age_s")) if live.get("age_s") is not None else "", "age_s": live.get("age_s"),
            "errors": live.get("errors") or [], "dispatcher": disp,
            "transmitting": sum(1 for w in wv if w["transmitting"])}


def silent_for(view: dict) -> float:
    """How long the dispatcher has not reported: 0 without any snapshot (a fresh
    start: nothing to go by yet), else the age of its last one."""
    return float(view.get("age_s") or 0)


def problems(view: dict, minutes: int = 1) -> list[str]:
    """What the banner shows: a service down or a worker in error for more than `minutes`."""
    limit = minutes * 60
    out = []
    for s in view["services"]:
        if s["name"] == "dispatcher" and view["stale"]:
            if silent_for(view) > limit:
                out.append(tr("The dispatcher is not reporting ({split}).", split=s['word'].split(': ', 1)[-1]))
        elif s["color"] == "red" and s["down_s"] > limit:
            out.append(tr("Service {name} is {word} for {down_for}.", name=s['name'], word=s['word'], down_for=s['down_for']))
    for w in view["workers"]:
        if w["status"] == "error" and w["error_s"] > limit:
            out.append(tr("Worker {name} is in error for {in_state}: {note}", name=w['name'], in_state=w['in_state'], note=w['note'][:160]))
    return out


# ---------- charts ----------

CHART_W = 720


def chart(rows: list[dict], hours: int = 24, now: datetime | None = None) -> dict:
    """A state strip (one band per run of the same state) and traffic lines over `hours`."""
    now = now or datetime.now(UTC)
    span = hours * 3600
    segs: list[dict] = []
    rx, tx = [], []
    top = max([float(r["rx_bps"] or 0) for r in rows] + [float(r["tx_bps"] or 0) for r in rows] + [1.0])
    for r in rows:
        x = CHART_W * (1 - (now - r["at"]).total_seconds() / span)
        if x < 0:
            continue
        x = round(x, 1)
        if segs and segs[-1]["state"] == r["state"] and x - segs[-1]["end"] <= 2.0:
            segs[-1]["end"] = x + CHART_W / (hours * 60)
        else:
            segs.append({"x": x, "end": x + CHART_W / (hours * 60), "state": r["state"]})
        rx.append(f"{x},{round(58 - 56 * float(r['rx_bps'] or 0) / top, 1)}")
        tx.append(f"{x},{round(58 - 56 * float(r['tx_bps'] or 0) / top, 1)}")
    for s in segs:
        s["w"] = round(max(s["end"] - s["x"], 0.5), 1)
    return {"segments": segs, "rx": " ".join(rx), "tx": " ".join(tx), "top": rate(top), "width": CHART_W,
            "hours": hours, "empty": not rows}


# ---------- the task graph of a project ----------

NODE_W, NODE_H, GAP_X, GAP_Y = 190, 46, 60, 18


def task_graph(jobs: list[dict]) -> dict:
    """Columns by depth (a job sits right of every job it depends on); edges from
    each dependency to the job, and dashed from a split job to its parts."""
    by_id = {j["id"]: j for j in jobs}
    depth: dict[int, int] = {}

    def level(jid: int, seen: frozenset = frozenset()) -> int:
        if jid in depth:
            return depth[jid]
        if jid in seen:
            return 0                                       # a cycle cannot happen; never loop
        j = by_id[jid]
        parents = [d for d in j.get("depends_on") or [] if d in by_id]
        if j.get("parent_id") in by_id:
            parents.append(j["parent_id"])
        depth[jid] = 1 + max((level(p, seen | {jid}) for p in parents), default=-1)
        return depth[jid]

    for jid in sorted(by_id):
        level(jid)
    columns: dict[int, list[int]] = {}
    for jid in sorted(by_id):
        columns.setdefault(depth[jid], []).append(jid)
    pos = {}
    for col, ids in columns.items():
        for row, jid in enumerate(ids):
            pos[jid] = (20 + col * (NODE_W + GAP_X), 20 + row * (NODE_H + GAP_Y))
    nodes = []
    for jid, (x, y) in pos.items():
        j = by_id[jid]
        title = j["title"] if len(j["title"]) <= 26 else j["title"][:25] + "…"
        nodes.append({"id": jid, "x": x, "y": y, "title": title, "full": j["title"], "status": j["status"],
                      "worker": j.get("worker_name") or "", "questions": j.get("has_questions")})
    edges = []
    for jid, j in by_id.items():
        x2, y2 = pos[jid][0], pos[jid][1] + NODE_H / 2
        links = [(d, False) for d in j.get("depends_on") or [] if d in pos]
        if j.get("parent_id") in pos:
            links.append((j["parent_id"], True))
        for src, split in links:
            x1, y1 = pos[src][0] + NODE_W, pos[src][1] + NODE_H / 2
            mid = (x1 + x2) / 2
            edges.append({"d": f"M{x1},{y1} C{mid},{y1} {mid},{y2} {x2},{y2}", "split": split})
    width = 40 + (max(columns, default=0) + 1) * (NODE_W + GAP_X) - GAP_X
    height = 40 + max((len(v) for v in columns.values()), default=1) * (NODE_H + GAP_Y) - GAP_Y
    return {"nodes": nodes, "edges": edges, "width": width, "height": height, "w": NODE_W, "h": NODE_H}


# ---------- diffs ----------

def diff_lines(diff: str) -> list[tuple[str, str]]:
    """(css class, line) for the job page's diff."""
    out = []
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            cls = "file"
        elif line.startswith(("+++", "---", "index ", "new file", "deleted file", "similarity", "rename ")):
            cls = "meta"
        elif line.startswith("@@"):
            cls = "hunk"
        elif line.startswith("+"):
            cls = "add"
        elif line.startswith("-"):
            cls = "del"
        else:
            cls = ""
        out.append((cls, line))
    return out
