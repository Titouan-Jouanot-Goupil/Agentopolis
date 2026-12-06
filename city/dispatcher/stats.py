"""The VM's state for the Status page, measured by the dispatcher.

The dispatcher sees the host kernel's /proc (CPU and memory counters are not
namespaced) and holds the Docker socket, so it can measure what the website
cannot: the VM's CPU, memory and disk, each running container's CPU and
memory, and the disk used by Docker's images, volumes and build cache and by
the projects. It saves one snapshot in city_state ('vm_stats') every minute;
the website only reads it. Docker's disk usage and the projects' size cost a
few seconds, so they are measured every 10 minutes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from city.version import city_version

log = logging.getLogger("city.dispatcher.stats")

SAMPLE_SECONDS = 60
DISK_SECONDS = 600


def cpu_times(stat_text: str) -> tuple[int, int]:
    """(busy, total) jiffies from /proc/stat's first line. Guest time is already
    counted in user time, so only the first eight fields add up."""
    fields = [int(x) for x in stat_text.splitlines()[0].split()[1:9]]
    fields += [0] * (8 - len(fields))
    idle = fields[3] + fields[4]                       # idle + iowait
    total = sum(fields)
    return total - idle, total


def cpu_count(stat_text: str) -> int:
    n = sum(1 for line in stat_text.splitlines() if line.startswith("cpu") and line[3:4].isdigit())
    return n or (os.cpu_count() or 1)


def meminfo(text: str) -> dict[str, int]:
    """/proc/meminfo in bytes."""
    out = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            out[key] = int(parts[0]) * (1024 if parts[1:2] == ["kB"] else 1)
    return out


def dir_usage(path: str | Path) -> int:
    """Bytes on disk under path (allocated blocks), without following links."""
    total = 0
    for root, dirs, files in os.walk(path, onerror=lambda e: None):
        for name in dirs + files:
            try:
                total += os.lstat(os.path.join(root, name)).st_blocks * 512
            except OSError:
                pass
    return total


def container_label(c: dict) -> str:
    """What a container is, in the city's words."""
    labels = c.get("Labels") or {}
    role = labels.get("city.role")
    if role == "job":
        return f"job {labels.get('city.job', '?')} on {labels.get('city.worker', '?')}"
    if role in ("test", "login"):
        return f"{role} of {labels.get('city.worker', '?')}"
    if role == "git":
        return f"git task ({labels.get('city.op', '?')})"
    return labels.get("com.docker.compose.service") or "other"


class Sampler:
    """Keeps the previous counters, so each snapshot can turn them into rates."""

    def __init__(self, docker, projects_dir: str | Path, proc: str | Path = "/proc"):
        self.docker = docker
        self.projects_dir = Path(projects_dir)
        self.proc = Path(proc)
        self.prev_cpu: tuple[int, int] | None = None
        self.prev_containers: dict[str, tuple[int, int]] = {}
        self.disk: dict | None = None
        self.disk_at = 0.0

    def host(self) -> dict:
        stat_text = (self.proc / "stat").read_text()
        busy, total = cpu_times(stat_text)
        cpu_percent = None
        if self.prev_cpu and total > self.prev_cpu[1]:
            cpu_percent = round(100 * (busy - self.prev_cpu[0]) / (total - self.prev_cpu[1]), 1)
        self.prev_cpu = (busy, total)
        mem = meminfo((self.proc / "meminfo").read_text())
        load = [float(x) for x in (self.proc / "loadavg").read_text().split()[:3]]
        uptime = float((self.proc / "uptime").read_text().split()[0])
        disk = shutil.disk_usage(self.projects_dir)
        return {
            "cpus": cpu_count(stat_text), "cpu_percent": cpu_percent, "load": load, "uptime_s": int(uptime),
            "mem_total": mem.get("MemTotal", 0), "mem_available": mem.get("MemAvailable", 0),
            "swap_total": mem.get("SwapTotal", 0), "swap_free": mem.get("SwapFree", 0),
            "disk_total": disk.total, "disk_used": disk.used, "disk_free": disk.free,
        }

    async def containers(self) -> list[dict]:
        """Each running container: CPU as a share of the whole VM since the last
        sample, and memory without the reclaimable file cache (as `docker stats`)."""
        out, seen = [], {}
        for c in await self.docker.running():
            cid = c["Id"]
            try:
                s = await self.docker.stats(cid)
            except Exception as exc:  # noqa: BLE001 - a container may stop between list and stats
                log.debug("stats of %s: %s", cid[:12], exc)
                continue
            cpu = s.get("cpu_stats") or {}
            used_ns = int((cpu.get("cpu_usage") or {}).get("total_usage") or 0)
            system_ns = int(cpu.get("system_cpu_usage") or 0)
            seen[cid] = (used_ns, system_ns)
            cpu_percent = None
            prev = self.prev_containers.get(cid)
            if prev and system_ns > prev[1] and used_ns >= prev[0]:
                cpu_percent = round(100 * (used_ns - prev[0]) / (system_ns - prev[1]), 1)
            mem = s.get("memory_stats") or {}
            cache = int((mem.get("stats") or {}).get("inactive_file") or 0)
            usage = max(int(mem.get("usage") or 0) - cache, 0)
            out.append({"name": (c.get("Names") or ["/?"])[0].lstrip("/"), "what": container_label(c),
                        "cpu_percent": cpu_percent, "mem_used": usage, "mem_limit": int(mem.get("limit") or 0)})
        self.prev_containers = seen
        out.sort(key=lambda x: x["mem_used"], reverse=True)
        return out

    async def city_disk(self, now: float) -> dict | None:
        """Docker's images, volumes, containers and build cache, and the projects
        (a bind mount, not a volume). Measured every DISK_SECONDS."""
        if self.disk is not None and now - self.disk_at < DISK_SECONDS:
            return self.disk
        df = await self.docker.disk_usage()
        volumes = [{"name": v.get("Name", "?"), "size": max(int((v.get("UsageData") or {}).get("Size") or 0), 0)}
                   for v in df.get("Volumes") or []]
        volumes.sort(key=lambda v: v["size"], reverse=True)
        self.disk = {
            "images": int(df.get("LayersSize") or 0),
            "image_count": len(df.get("Images") or []),
            "containers": sum(max(int(c.get("SizeRw") or 0), 0) for c in df.get("Containers") or []),
            "volumes": volumes,
            "build_cache": sum(max(int(b.get("Size") or 0), 0) for b in df.get("BuildCache") or []
                               if not b.get("Shared")),
            "projects": await asyncio.to_thread(dir_usage, self.projects_dir),
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        self.disk_at = now
        return self.disk

    async def snapshot(self) -> dict:
        snap: dict = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "host": self.host(),
                      "containers": [], "disk": self.disk, "errors": [], "city": city_version()}
        try:
            snap["containers"] = await self.containers()
        except Exception as exc:  # noqa: BLE001 - the host part is still worth saving
            snap["errors"].append(f"containers: {type(exc).__name__}: {str(exc)[:200]}")
        try:
            snap["disk"] = await self.city_disk(time.monotonic())
        except Exception as exc:  # noqa: BLE001
            snap["errors"].append(f"disk usage: {type(exc).__name__}: {str(exc)[:200]}")
        return snap
