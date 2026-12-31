"""The Status page: the VM's CPU, memory and disk, the disk the city uses, and
each running container. The dispatcher measures (it holds the Docker socket
and reads the host's /proc); this page only reads its last snapshot."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.version import version_text
from city.web.pages import admin, render
from city.web.i18n import tr

router = APIRouter()

STALE_SECONDS = 180          # three missed samples: the dispatcher is not reporting
VOLUMES = {
    "pgdata": ("Database", "PostgreSQL: projects, jobs, events, sessions"),
    "ollama": ("Local models", "Ollama's downloaded models"),
    "planner-home": ("Planner home", "Claude Code's login, settings and conversations"),
    "planner-run": ("Planner socket", "the terminal's socket"),
}


def pct(part: float | None, whole: float | None) -> float:
    return round(100 * part / whole, 1) if part is not None and whole else 0.0


def uptime(seconds: int) -> str:
    d, rest = divmod(int(seconds), 86400)
    h, rest = divmod(rest, 3600)
    return f"{d} d {h} h" if d else (f"{h} h {rest // 60} min" if h else f"{rest // 60} min")


def volume_part(name: str, size: int, project: str) -> dict:
    short = name.removeprefix(f"{project}_")
    if short in VOLUMES:
        label, note = (tr(x) for x in VOLUMES[short])
    elif short.startswith("login-"):
        label, note = tr("Login of {worker}", worker=short.removeprefix("login-")), tr("a worker's own sign-in volume")
    else:
        label, note = tr("Volume {name}", name=name), tr("a Docker volume")
    return {"label": label, "size": size, "note": tr("{note} (volume {name})", note=note, name=name)}


def view(snap: dict | None, project: str, now: datetime) -> dict | None:
    """Numbers ready for the template: percentages, labels and the city's disk parts."""
    if not snap:
        return None
    h = snap["host"]
    mem_used = h["mem_total"] - h["mem_available"]
    v = {
        "saved_at": snap["saved_at"], "stale": (now - snap["saved_at"]).total_seconds() > STALE_SECONDS,
        "cpu": h.get("cpu_percent"), "cpus": h["cpus"], "load": h["load"], "uptime": uptime(h["uptime_s"]),
        "mem_used": mem_used, "mem_total": h["mem_total"], "mem_available": h["mem_available"],
        "mem_percent": pct(mem_used, h["mem_total"]),
        "swap_total": h["swap_total"], "swap_used": h["swap_total"] - h["swap_free"],
        "disk_used": h["disk_used"], "disk_total": h["disk_total"], "disk_free": h["disk_free"],
        "disk_percent": pct(h["disk_used"], h["disk_used"] + h["disk_free"]),
        "errors": snap.get("errors") or [], "parts": [], "city_total": 0, "rest": 0, "disk_at": None,
        "containers": [],
        "web_version": version_text(),
        "dispatcher_version": version_text(snap["city"]) if isinstance(snap.get("city"), dict) else None,
    }
    for c in snap.get("containers") or []:
        limited = 0 < c["mem_limit"] < h["mem_total"]
        v["containers"].append({**c, "limited": limited,
                                "mem_percent": pct(c["mem_used"], c["mem_limit"] if limited else h["mem_total"])})
    disk = snap.get("disk")
    if disk:
        parts = [{"label": tr("Docker images"), "size": disk["images"],
                  "note": tr("{n} images: the city's, the workers' and the models' runtime", n=disk["image_count"])}]
        parts += [volume_part(x["name"], x["size"], project) for x in disk["volumes"]]
        parts += [
            {"label": tr("Projects"), "size": disk["projects"],
             "note": tr("/srv/city/projects: clones, job workspaces and logs")},
            {"label": tr("Build cache"), "size": disk["build_cache"],
             "note": tr("left by image builds; docker builder prune frees it (the next build is slower)")},
            {"label": tr("Containers' own files"), "size": disk["containers"], "note": tr("what containers wrote outside volumes")},
        ]
        parts = [p for p in parts if p["size"] > 0]
        parts.sort(key=lambda p: p["size"], reverse=True)
        v["parts"] = parts
        v["city_total"] = sum(p["size"] for p in parts)
        v["rest"] = max(h["disk_used"] - v["city_total"], 0)
        v["disk_at"] = datetime.fromisoformat(disk["at"])
    cs = snap.get("containers") or []
    v["city_cpu"] = round(sum(c.get("cpu_percent") or 0 for c in cs), 1)
    v["city_mem"] = sum(c.get("mem_used") or 0 for c in cs)
    v["city_mem_percent"] = pct(v["city_mem"], h["mem_total"])
    v["city_disk_percent"] = pct(v["city_total"], h["disk_used"] + h["disk_free"])
    return v


async def _view(request: Request) -> dict | None:
    snap = await request.app.state.records.stats_get()
    return view(snap, request.app.state.settings.compose_project, datetime.now(UTC))


@router.get("/status", response_class=HTMLResponse)
async def status_page(request: Request) -> Response:
    session = await admin(request)
    return render(request, "status.html", session, v=await _view(request))


@router.get("/status/live", response_class=HTMLResponse)
async def status_live(request: Request) -> Response:
    """The numbers, polled every 30 s by the page."""
    session = await admin(request)
    return render(request, "partials/status_live.html", session, v=await _view(request))
