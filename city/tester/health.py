"""Health checks, every 15 minutes.

Containers running, healthy and not restarting in a loop; disk and memory
headroom; a backup younger than 26 hours; the public certificate valid for 14
more days or longer; the last status heartbeat pushed less than 7 hours ago;
only the expected ports answering on the VM's public address.
"""

from __future__ import annotations

import asyncio
import os
import socket
import ssl
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from city.security.compose import run as run_cmd
from city.tester.run import SERVICES, TestRun, services_state

STATUS = Path(os.environ.get("CITY_STATUS_DIR", "/srv/city/status"))
# The host's disk (any folder of /srv/city mounted here), and the drill's small volume.
DISK_PATHS = {"disk": os.environ.get("CITY_DISK_PATH", "/srv/city/backups"),
              "drill volume": os.environ.get("CITY_DRILL_VOLUME", "/drill-volume")}
BACKUP_MAX_AGE = timedelta(hours=26)
HEARTBEAT_MAX_AGE = timedelta(hours=7)
CERT_MIN_DAYS = 14
RESTARTS_KEY = "tester_restarts"
ALWAYS_OPEN = (22, 80, 443)          # SSH, HTTP, HTTPS
# A quick look every 15 minutes; the website check scans all 65535 ports.
COMMON_PORTS = (21, 23, 25, 53, 110, 111, 135, 139, 143, 445, 465, 587, 993, 995, 1433, 1521, 2049, 2375, 2376,
                3000, 3001, 3030, 3031, 3032, 3306, 3389, 4243, 5000, 5432, 5672, 5900, 6379, 6443, 8000, 8008,
                8080, 8081, 8443, 8888, 9000, 9090, 9200, 9443, 10250, 11211, 11434, 15672, 27017)


def disk_findings(run: TestRun, paths: dict[str, str] | None = None) -> dict:
    out = {}
    for name, path in (paths or DISK_PATHS).items():
        try:
            st = os.statvfs(path)
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        if not total:
            continue
        used = 100.0 * (total - st.f_bavail * st.f_frsize) / total
        out[name] = round(used, 1)
        severity = "high" if used >= 90 else "medium" if used >= 80 else None
        if severity:
            run.find(f"disk:{path}", severity, f"{name.capitalize()} {used:.0f}% full ({path})",
                     f"{(st.f_bavail * st.f_frsize) / 1e9:.2f} GB left of {total / 1e9:.2f} GB.")
    return out


def memory_findings(run: TestRun, meminfo: str = "/proc/meminfo") -> int | None:
    values = {}
    try:
        for line in Path(meminfo).read_text().splitlines():
            key, _, rest = line.partition(":")
            values[key] = int(rest.split()[0])
    except (OSError, ValueError, IndexError):
        return None
    total, avail = values.get("MemTotal"), values.get("MemAvailable")
    if not total or avail is None:
        return None
    pct = round(100 * avail / total)
    if pct < 10:
        run.find("memory", "high" if pct < 5 else "medium", f"Only {pct}% of the VM's memory is available",
                 f"{avail // 1024} MB available of {total // 1024} MB.")
    return pct


def restart_findings(run: TestRun, state: dict[str, dict], before: dict) -> dict:
    now = {svc: s["restarts"] for svc, s in state.items()}
    for svc in SERVICES:
        s = state.get(svc)
        if not s:
            run.find(f"service:{svc}", "high", f"Service {svc} has no container")
            continue
        if s["status"] == "restarting" or (s["restarts"] - before.get(svc, s["restarts"]) >= 3):
            run.find(f"restart-loop:{svc}", "high", f"Service {svc} is restarting in a loop",
                     f"{s['restarts']} restarts in all, {s['restarts'] - before.get(svc, 0)} since the last check.")
        elif s["status"] != "running":
            run.find(f"service:{svc}", "high", f"Service {svc} is {s['status']}", f"exit code {s.get('exit')}")
        elif s["health"] not in ("healthy", None, "starting"):
            run.find(f"service:{svc}", "high", f"Service {svc} is {s['health']}")
    return now


async def backup_findings(run: TestRun, records) -> str | None:
    ok = [b for b in await records.backups_recent(10) if b["result"] == "ok"]
    if not ok:
        run.find("backup", "high", "No database backup has succeeded yet")
        return None
    age = datetime.now(UTC) - ok[0]["at"]
    if age > BACKUP_MAX_AGE:
        run.find("backup", "high", f"The last good backup is {age.total_seconds() / 3600:.0f} hours old",
                 f"{ok[0]['file']}; the nightly backup should run every night.")
    return ok[0]["file"]


def cert_days(host: str, port: int = 443, timeout: float = 10) -> float:
    """Days the public certificate stays valid. Raises ssl.SSLError when invalid."""
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=timeout) as sock, \
            ctx.wrap_socket(sock, server_hostname=host) as tls:
        cert = tls.getpeercert()
    return (ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) / 86400


async def cert_findings(run: TestRun, public_url: str) -> float | None:
    host = urlsplit(public_url).hostname
    if not host:
        return None
    try:
        days = await asyncio.to_thread(cert_days, host)
    except ssl.SSLError as exc:
        run.find("tls:certificate", "critical", "The public certificate is not valid", str(exc)[:500])
        return None
    except OSError as exc:
        run.find("public:unreachable", "high", "The public address does not answer on port 443", str(exc)[:300])
        return None
    if days < CERT_MIN_DAYS:
        run.find("tls:expiry", "critical" if days < 3 else "high",
                 f"The public certificate expires in {days:.0f} days", "Renew it (certbot renew, as root).")
    return round(days, 1)


async def heartbeat_findings(run: TestRun) -> float | None:
    """Hours since the status repo last received a push (origin/main's newest commit)."""
    if not (STATUS / ".git").is_dir():
        return None
    gitconfig = Path("/tmp/tester-gitconfig")
    gitconfig.write_text(f"[safe]\n\tdirectory = {STATUS}\n\tdirectory = {STATUS}/.git\n")
    env = {"GIT_CONFIG_GLOBAL": str(gitconfig), "GIT_OPTIONAL_LOCKS": "0"}
    code, out = await run_cmd(["git", "-C", str(STATUS), "log", "-1", "--format=%ct", "origin/main"],
                              timeout=30, env=env)
    if code != 0 or not out.strip().isdigit():
        run.find("heartbeat", "high", "The status repo has never been pushed", out[-300:])
        return None
    hours = (time.time() - int(out.strip())) / 3600
    if hours > HEARTBEAT_MAX_AGE.total_seconds() / 3600:
        run.find("heartbeat", "high", f"The last status report was pushed {hours:.0f} hours ago",
                 "The reporter queues reports when GitHub cannot be reached; see ops/status.py show.")
    return round(hours, 1)


async def open_ports(host: str, ports, timeout: float = 1.5, concurrency: int = 400) -> list[int]:
    sem = asyncio.Semaphore(concurrency)
    found: list[int] = []

    async def probe(port: int) -> None:
        async with sem:
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
            except (OSError, TimeoutError):
                return
            found.append(port)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    await asyncio.gather(*(probe(p) for p in ports))
    return sorted(found)


def public_ip(public_url: str) -> str | None:
    host = urlsplit(public_url).hostname
    if not host:
        return None
    try:
        return socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except (OSError, IndexError):
        return None


async def port_findings(run: TestRun, public_url: str, expected: list[int], ports) -> list[int] | None:
    ip = await asyncio.to_thread(public_ip, public_url)
    if not ip:
        return None
    allowed = set(ALWAYS_OPEN) | set(expected)
    found = await open_ports(ip, sorted(set(ports) | allowed))
    for port in found:
        if port not in allowed:
            run.find(f"port:{port}", "high", f"Port {port} answers on the VM's public address",
                     "Close it, or list it in expected_ports in /srv/city/settings.toml if it is meant to be open.")
    return found


async def check(svc, run: TestRun, *, ports=COMMON_PORTS) -> None:
    settings, records = svc.settings, svc.records
    state = await services_state(svc.docker)
    before = (await records.state_get(RESTARTS_KEY)) or {}
    before.pop("at", None)
    run.summary["services"] = {k: f"{v['status']}" + (f", {v['health']}" if v["health"] else "")
                               for k, v in sorted(state.items())}
    await records.state_set(RESTARTS_KEY, restart_findings(run, state, before))
    run.summary["disk_pct"] = disk_findings(run)
    run.summary["memory_available_pct"] = memory_findings(run)
    run.summary["last_backup"] = await backup_findings(run, records)
    run.summary["heartbeat_hours"] = await heartbeat_findings(run)
    if settings.public_url:
        run.summary["cert_days"] = await cert_findings(run, settings.public_url)
        run.summary["open_ports"] = await port_findings(run, settings.public_url, settings.expected_ports, ports)
    else:
        run.log("public_url is not set: certificate and port checks skipped")
    run.log(f"{len(run.findings)} finding(s)")
