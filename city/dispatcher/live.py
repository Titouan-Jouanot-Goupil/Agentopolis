"""The city's live state for the City page, sampled by the dispatcher every 2 s.

The dispatcher holds the Docker socket, so it reads what the website cannot:
each service's container (running, healthy, restarts, exit code), and the CPU,
memory and network traffic of the services and of every running job container
(one-shot stats: a few milliseconds each). It saves one snapshot in city_state
('live'); the website reads it every 2 seconds, so a stopped container turns
red within a few seconds. A service seen once and then gone (removed) stays
listed as missing.

Every minute the averages go to live_minutes (kept 7 days) for the cards'
charts, and every 10 seconds the last log lines of each service to 'live_logs'.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime

from city.adapters.common import strip_ansi
from city.dispatcher.docker import service_of  # noqa: F401 - the sampler's and the dispatcher's

log = logging.getLogger("city.dispatcher.live")

LIVE_SECONDS = 2.0
LOG_SECONDS = 10.0
MINUTE = 60.0
MOVED_BYTES = 512             # more than this in one sample counts as traffic
LOG_LINES = 40
FORGET_SECONDS = 86400       # a known service missing this long is forgotten


def health_of(info: dict) -> str:
    h = (info.get("State") or {}).get("Health") or {}
    return h.get("Status") or "none"


def health_at(info: dict) -> str | None:
    """When the last health check ended: a service's last sign of life."""
    entries = ((info.get("State") or {}).get("Health") or {}).get("Log") or []
    return entries[-1].get("End") if entries else None


def traffic(stats: dict) -> tuple[int, int]:
    rx = tx = 0
    for n in (stats.get("networks") or {}).values():
        rx += int(n.get("rx_bytes") or 0)
        tx += int(n.get("tx_bytes") or 0)
    return rx, tx


def memory(stats: dict) -> tuple[int | None, int | None]:
    m = stats.get("memory_stats") or {}
    usage = m.get("usage")
    if usage is None:
        return None, None
    inactive = (m.get("stats") or {}).get("inactive_file") or (m.get("stats") or {}).get("total_inactive_file") or 0
    return max(int(usage) - int(inactive), 0), m.get("limit")


def cpu_counters(stats: dict) -> tuple[int, int]:
    c = stats.get("cpu_stats") or {}
    return int((c.get("cpu_usage") or {}).get("total_usage") or 0), int(c.get("system_cpu_usage") or 0)


class LiveSampler:
    def __init__(self, docker, project: str, known: list[str] | None = None, output_at=None):
        self.docker, self.project = docker, project
        self.known: set[str] = set(known or [])
        self.prev: dict[str, tuple[float, int, int, int, int]] = {}   # cid: (time, rx, tx, cpu, system)
        self.moved: dict[str, float] = {}                              # cid: wall time traffic last moved
        self.output_at = output_at or (lambda job_id: None)            # the dispatcher's last log change of a job
        self.minute: dict[tuple[str, str], list[dict]] = {}
        self.down_since: dict[str, float] = {}                         # service: when it turned red

    async def measure(self, cid: str, now: float) -> dict:
        """CPU (share of the whole VM), memory, traffic rates and the last time it moved."""
        try:
            st = await self.docker.stats(cid)
        except Exception:  # noqa: BLE001 - a container stopping between list and stats
            return {}
        rx, tx = traffic(st)
        cpu, system = cpu_counters(st)
        mem, limit = memory(st)
        out: dict = {"mem": mem, "mem_limit": limit, "rx_bps": 0.0, "tx_bps": 0.0, "cpu_pct": None}
        prev = self.prev.get(cid)
        if prev:
            dt = max(now - prev[0], 0.001)
            drx, dtx = max(rx - prev[1], 0), max(tx - prev[2], 0)
            out["rx_bps"], out["tx_bps"] = round(drx / dt, 1), round(dtx / dt, 1)
            if drx + dtx > MOVED_BYTES:
                self.moved[cid] = now
            dsys = system - prev[4]
            if dsys > 0:
                out["cpu_pct"] = round(100.0 * max(cpu - prev[3], 0) / dsys, 2)
        self.prev[cid] = (now, rx, tx, cpu, system)
        if cid in self.moved:
            out["moved_at"] = self.moved[cid]
        return out

    async def snapshot(self) -> dict:
        now = time.time()
        snap: dict = {"sampled_at": datetime.now(UTC).isoformat(timespec="seconds"), "services": {}, "jobs": {},
                      "errors": []}
        seen: set[str] = set()
        try:
            containers = await self.docker.list(f"com.docker.compose.project={self.project}", all_=True)
        except Exception as exc:  # noqa: BLE001
            snap["errors"].append(f"docker: {type(exc).__name__}: {str(exc)[:200]}")
            containers = None
        if containers is not None:
            for c in containers:
                svc = service_of(c)
                if not svc:
                    continue
                seen.add(svc)
                try:
                    info = await self.docker.inspect(c["Id"]) or {}
                except Exception:  # noqa: BLE001
                    info = {}
                state = info.get("State") or {}
                entry = {"state": state.get("Status") or c.get("State") or "unknown", "health": health_of(info),
                         "restarts": int(info.get("RestartCount") or 0), "started_at": state.get("StartedAt"),
                         "finished_at": state.get("FinishedAt"), "exit_code": state.get("ExitCode"),
                         "oom": bool(state.get("OOMKilled")), "id": c["Id"][:12], "health_at": health_at(info),
                         "restarting": bool(state.get("Restarting"))}
                if entry["state"] == "running":
                    entry.update(await self.measure(c["Id"], now))
                snap["services"][svc] = entry
            for svc in self.known - seen:
                since = self.down_since.get(svc, now)
                if now - since > FORGET_SECONDS:            # gone for a day: a service removed from compose.yaml
                    self.known.discard(svc)
                    self.down_since.pop(svc, None)
                    continue
                snap["services"][svc] = {"state": "missing", "health": "none", "restarts": 0}
            self.known |= seen
            for svc, entry in snap["services"].items():
                if service_state(entry) == "red":
                    entry["down_since"] = self.down_since.setdefault(svc, now)
                else:
                    self.down_since.pop(svc, None)
            try:
                jobs = await self.docker.list("city.role=job", all_=False)
            except Exception as exc:  # noqa: BLE001
                snap["errors"].append(f"jobs: {type(exc).__name__}")
                jobs = []
            for c in jobs:
                labels = c.get("Labels") or {}
                job_id = labels.get("city.job")
                if not job_id:
                    continue
                entry = {"worker": labels.get("city.worker"), "container": (c.get("Names") or ["?"])[0].lstrip("/")}
                entry.update(await self.measure(c["Id"], now))
                out = self.output_at(int(job_id)) if job_id.isdigit() else None
                if out:
                    entry["output_at"] = out
                snap["jobs"][job_id] = entry
            alive = {c["Id"] for c in containers} | {c["Id"] for c in jobs}
            for cid in list(self.prev):
                if cid not in alive:
                    self.prev.pop(cid, None)
                    self.moved.pop(cid, None)
        snap["known"] = sorted(self.known)
        self.add_minute(snap)
        return snap

    def add_minute(self, snap: dict) -> None:
        for name, s in snap["services"].items():
            self.minute.setdefault(("service", name), []).append(
                {"state": service_state(s), "rx": s.get("rx_bps") or 0, "tx": s.get("tx_bps") or 0,
                 "cpu": s.get("cpu_pct"), "mem": s.get("mem")})
        by_worker: dict[str, dict] = {}
        for j in snap["jobs"].values():
            w = by_worker.setdefault(j.get("worker") or "?", {"state": "working", "rx": 0, "tx": 0, "cpu": 0, "mem": 0})
            w["rx"] += j.get("rx_bps") or 0
            w["tx"] += j.get("tx_bps") or 0
            w["cpu"] += j.get("cpu_pct") or 0
            w["mem"] += j.get("mem") or 0
        for name, w in by_worker.items():
            self.minute.setdefault(("worker", name), []).append(w)

    def minute_rows(self, at: datetime) -> list[tuple]:
        """The minute's averages (worst state wins), then a fresh minute."""
        rows = []
        order = ["red", "amber", "grey", "green"]
        for (kind, name), samples in self.minute.items():
            if not samples:
                continue
            n = len(samples)
            state = min((s["state"] for s in samples), key=lambda s: order.index(s) if s in order else 0)
            cpus = [s["cpu"] for s in samples if s["cpu"] is not None]
            mems = [s["mem"] for s in samples if s["mem"] is not None]
            rows.append((at, kind, name, state, sum(s["rx"] for s in samples) / n, sum(s["tx"] for s in samples) / n,
                         sum(cpus) / len(cpus) if cpus else None, int(sum(mems) / len(mems)) if mems else None))
        self.minute = {}
        return rows

    async def service_logs(self, snap: dict) -> dict:
        out = {}
        for name, s in snap["services"].items():
            if not s.get("id"):
                continue
            try:
                stdout, stderr = await self.docker.logs(s["id"], tail=LOG_LINES)
            except Exception:  # noqa: BLE001
                continue
            lines = [strip_ansi(x)[:500] for x in (stdout + stderr).splitlines() if x.strip()]
            out[name] = lines[-LOG_LINES:]
        return out


def service_state(s: dict) -> str:
    """green: up and healthy; amber: starting; red: down, unhealthy, restarting or missing."""
    state, health = s.get("state"), s.get("health")
    if state == "running":
        if health == "unhealthy":
            return "red"
        if health == "starting":
            return "amber"
        return "green"
    if state in ("created",):
        return "amber"
    return "red"


def worker_color(status: str, running: int = 0) -> str:
    """green: working; hollow: idle; amber: sleeping; red: error; grey: disabled, locked, removed."""
    if status == "working" or running:
        return "green"
    return {"idle": "hollow", "sleeping": "amber", "error": "red"}.get(status, "grey")
