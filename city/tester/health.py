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
from city.tester.run import OPTIONAL_SERVICES, SERVICES, TestRun, city_busy, services_state

STATUS = Path(os.environ.get("CITY_STATUS_DIR", "/srv/city/status"))
# The host's disk (any folder of /srv/city mounted here), and the drill's small volume.
DISK_PATHS = {"disk": os.environ.get("CITY_DISK_PATH", "/srv/city/backups"),
              "drill volume": os.environ.get("CITY_DRILL_VOLUME", "/drill-volume")}
BACKUP_MAX_AGE = timedelta(hours=26)
HEARTBEAT_MAX_AGE = timedelta(hours=7)
CERT_MIN_DAYS = 14
RESTARTS_KEY = "tester_restarts"
UNHEALTHY_KEY = "watchdog_unhealthy"
DISK_KEY = "watchdog_disk"
CLEANUP_REQUEST_KEY = "watchdog_cleanup_now"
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
        severity = "critical" if used >= 95 else "high" if used >= 90 else "medium" if used >= 85 else None
        if severity:
            run.find(f"disk:{path}", severity, f"{name.capitalize()} {used:.0f}% full ({path})",
                     f"{(st.f_bavail * st.f_frsize) / 1e9:.2f} GB left of {total / 1e9:.2f} GB.")
    return out


async def watchdog_disk(svc, run: TestRun, paths: dict[str, str] | None = None) -> dict[str, float]:
    """Bound disk actions: clean once at 85%, pause at 95%, resume below 90%."""
    out = {}
    records = svc.records
    state = (await records.state_get(DISK_KEY)) or {}
    for name, path in (paths or DISK_PATHS).items():
        try:
            st = os.statvfs(path)
            total = st.f_blocks * st.f_frsize
            if not total:
                continue
            used = 100.0 * (total - st.f_bavail * st.f_frsize) / total
            out[name] = round(used, 1)
        except OSError:
            continue
        if name != "disk":
            continue
        if used >= 85:
            if not state.get("cleaned"):
                await disk_cleanup(svc, run)
                state["cleaned"] = True
                await records.state_set(DISK_KEY, state)
        if used >= 95:
            paused = await records.claims_paused()
            if not paused:
                await records.claims_pause("disk-full", f"watchdog disk at {used:.0f}%")
                run.find(f"disk-full:{path}", "critical", f"{name.capitalize()} disk is {used:.0f}% full",
                         "Job claims are paused. Free disk space below 90% to resume them automatically.")
            elif paused.get("reason") != "disk-full":
                run.log(f"{name} disk {used:.0f}%: job claims already paused by {paused.get('reason')}")
            state["paused"] = True
            await records.state_set(DISK_KEY, state)
        elif used < 90:
            paused = await records.claims_paused()
            if paused and paused.get("reason") == "disk-full":
                await records.claims_resume()
                state["paused"] = False
                await records.state_set(DISK_KEY, state)
                run.log(f"{name} disk {used:.0f}%: automatically resumed job claims")
            if state.get("cleaned") and used < 85:
                state = {}
                await records.state_delete(DISK_KEY)
    return out


async def disk_cleanup(svc, run: TestRun) -> None:
    """Prune Docker data here and ask the dispatcher to clean its writable mounts."""
    cache_gb = getattr(getattr(svc, "settings", None), "docker_build_cache_gb", 4)
    cache_cap = f"{cache_gb}gb"
    from city.security.patch import _buildx_prune_flag
    prune_flag = await _buildx_prune_flag()
    for cmd in (["docker", "image", "prune", "-f"],
                ["docker", "builder", "prune", "-af", prune_flag, cache_cap]):
        try:
            code, out = await run_cmd(cmd, timeout=900)
            last = (out.strip().splitlines() or ["done"])[-1]
            run.log(f"{' '.join(cmd[1:3])}: {last if code == 0 else 'failed: ' + out[-300:]}")
        except Exception as exc:  # noqa: BLE001 - cleanup never stops the health run
            run.log(f"{' '.join(cmd[1:3])}: failed: {type(exc).__name__}: {exc}")
    await _prune_old_worker_previous(svc, run)
    await svc.records.state_set(CLEANUP_REQUEST_KEY, {"requested": True})
    run.log("requested immediate expired-job and preview cleanup from the dispatcher")


async def _prune_old_worker_previous(svc, run: TestRun) -> None:
    """Remove :previous worker/scanner images older than 7 days when :latest exists.

    Service images (city-app, city-db, city-planner, city-security…) keep their
    :previous for rollback.  Images used by running containers are never removed.
    """
    docker = getattr(svc, "docker", None)
    if docker is None:
        return
    import time as _time
    from datetime import UTC as _UTC
    cutoff = _time.time() - 7 * 86400
    try:
        all_images = await docker.images()
    except Exception:  # noqa: BLE001
        return
    # Collect ids of images used by running containers.
    running_ids: set[str] = set()
    try:
        containers = await docker.list("city.managed", all_=False)
        for c in containers:
            iid = c.get("ImageID") or c.get("Image") or ""
            if iid:
                running_ids.add(iid.split(":")[-1] if ":" in iid else iid)
    except Exception:  # noqa: BLE001
        pass
    tagged: dict[str, dict] = {}
    for img in all_images:
        for tag in img.get("RepoTags") or []:
            tagged[tag] = img
    for name, img in list(tagged.items()):
        if not name.endswith(":previous"):
            continue
        base = name[: -len(":previous")]
        if not (base.startswith("city-worker-") or base.startswith("city-scanner-")):
            continue
        latest = tagged.get(f"{base}:latest")
        if latest is None:
            continue
        created = img.get("Created") or 0
        if isinstance(created, str):
            try:
                created = datetime.fromisoformat(created.rstrip("Z")).replace(tzinfo=_UTC).timestamp()
            except Exception:  # noqa: BLE001
                created = 0
        if created > cutoff:
            continue
        if img["Id"] == latest["Id"]:
            continue
        img_short = img["Id"].split(":")[-1] if ":" in img["Id"] else img["Id"]
        if img_short in running_ids or img["Id"] in running_ids:
            run.log(f"{name}: in use by a running container, keeping")
            continue
        try:
            removed = await docker.image_remove(name)
            if removed:
                run.log(f"{name}: removed (older than 7 days)")
        except Exception as exc:  # noqa: BLE001
            run.log(f"{name}: could not remove: {exc}")


async def planner_session_active(settings) -> bool:
    """Use the planner's existing idle command; an exit 1 means an admin session is active."""
    try:
        code, _ = await run_cmd(["docker", "compose", "exec", "-T", "planner", "python", "-m",
                                 "city.planner", "idle", str(settings.planner_idle_minutes)],
                                timeout=30, cwd=Path(os.environ.get("CITY_APP", "/srv/city/app")))
        return code != 0
    except Exception:  # noqa: BLE001 - fail safe: keep the existing active-session protection
        return True


async def watchdog_services(svc, run: TestRun, state: dict[str, dict]) -> None:
    """Two unhealthy checks restart once; two more checks red-flag and stop retrying."""
    records = svc.records
    saved = (await records.state_get(UNHEALTHY_KEY)) or {}
    try:
        busy = await city_busy(records)
    except (AttributeError, TypeError):
        busy = None
    planner_active = (await planner_session_active(svc.settings)
                      if state.get("planner", {}).get("health") not in ("healthy", None) else False)
    for svc_name, info in sorted(state.items()):
        bad = info["status"] != "running" or info["health"] not in ("healthy", None, "starting")
        key = f"watchdog:service:{svc_name}"
        entry = saved.get(svc_name, {})
        if busy and svc_name == "db":
            continue
        if not bad:
            if entry:
                saved.pop(svc_name, None)
            continue
        if entry.get("phase") == "restart_failed":
            run.find(key, "critical", f"Service {svc_name} could not be restarted by the watchdog",
                     entry.get("error") or "Open the failed restart task and fix the cause.")
            entry["stopped"] = True
            saved[svc_name] = entry
            continue
        if entry.get("phase") == "stopped":
            run.find(key, "critical", f"Service {svc_name} stayed unhealthy after its watchdog restart",
                     "Restart it again manually only after fixing the cause; automatic restarts are stopped.")
            continue
        if entry.get("stopped"):
            continue
        if entry.get("phase") == "restart_requested":
            continue
        if entry.get("phase") == "post_restart":
            checks = int(entry.get("checks", 0)) + 1
            entry["checks"] = checks
            saved[svc_name] = entry
            if checks >= 2:
                run.find(key, "critical", f"Service {svc_name} stayed unhealthy after its watchdog restart",
                         "Restart it again manually only after fixing the cause; automatic restarts are stopped.")
                entry["stopped"] = True
                entry["phase"] = "stopped"
                saved[svc_name] = entry
            continue
        checks = int(entry.get("checks", 0)) + 1
        entry["checks"] = checks
        saved[svc_name] = entry
        if checks >= 2:
            if svc_name == "planner" and planner_active and checks < 3:
                continue
            if not entry.get("restart_requested"):
                tid = await records.stask_create("restart", "watchdog",
                                                 {"service": svc_name, "reason": "unhealthy for 2 checks"})
                if tid:
                    entry["restart_requested"] = True
                    entry["phase"] = "restart_requested"
                    run.find(key, "high", f"Service {svc_name} is unhealthy",
                             "The watchdog queued one restart through the security service.")
                    saved[svc_name] = entry
    await records.state_set(UNHEALTHY_KEY, saved)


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
    for svc in SERVICES + tuple(o for o in OPTIONAL_SERVICES if o in state):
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


def page_findings(run: TestRun, state: dict | None, now: datetime) -> int:
    """The website's own page check (city/web/pagecheck.py): one finding per failing page,
    and one when it stopped reporting. Returns the number of failing pages."""
    if not state:
        return 0
    try:
        at = datetime.fromisoformat(str(state.get("at")))
    except ValueError:
        at = None
    if at is None or now - at > timedelta(minutes=45):
        run.find("pages:stale", "medium", "The website's page check has not reported for 45 minutes",
                 "It runs inside the web service every 15 minutes: look at `docker compose logs web`.")
        return 0
    failures = state.get("failures") or []
    for f in failures:
        detail = f.get("error") or f"HTTP {f.get('status')}"
        run.find(f"page:{f.get('path')}", "high", f"Page {f.get('path')} fails ({detail})",
                 "Signed-in request from the website's own page check; see `docker compose logs web`.")
    run.summary["pages"] = {"checked": state.get("checked", 0), "failing": len(failures)}
    return len(failures)


async def check(svc, run: TestRun, *, ports=COMMON_PORTS) -> None:
    settings, records = svc.settings, svc.records
    state = await services_state(svc.docker)
    before = (await records.state_get(RESTARTS_KEY)) or {}
    before.pop("at", None)
    run.summary["services"] = {k: f"{v['status']}" + (f", {v['health']}" if v["health"] else "")
                               for k, v in sorted(state.items())}
    await records.state_set(RESTARTS_KEY, restart_findings(run, state, before))
    try:
        page_findings(run, await records.state_get("page_check"), datetime.now(UTC))
    except Exception as exc:                     # noqa: BLE001 - the other checks still run
        run.log(f"page check state unreadable: {exc}")
    try:                                         # the weekly attack on the chat (prompt injection)
        from city.tester import chat_drill
        for f in await chat_drill.check(records, settings):
            run.find(f["key"], f["severity"], f["title"], f["detail"])
    except Exception as exc:                     # noqa: BLE001
        run.log(f"chat drill failed: {exc}")
    try:                                         # For admins items whose GitHub issues/PRs are closed
        from city.tester import admin_items
        done = await admin_items.check(records, settings)
        if done:
            run.log(f"For admins: {len(done['done'])} of {len(done['refs'])} GitHub reference(s) closed")
    except Exception as exc:                     # noqa: BLE001
        run.log(f"For admins check failed: {exc}")
    await watchdog_services(svc, run, state)
    run.summary["disk_pct"] = disk_findings(run)
    run.summary["disk_watch"] = await watchdog_disk(svc, run)
    run.summary["memory_available_pct"] = memory_findings(run)
    run.summary["last_backup"] = await backup_findings(run, records)
    run.summary["heartbeat_hours"] = await heartbeat_findings(run)
    if settings.public_url:
        run.summary["cert_days"] = await cert_findings(run, settings.public_url)
        run.summary["open_ports"] = await port_findings(run, settings.public_url, settings.expected_ports, ports)
    else:
        run.log("public_url is not set: certificate and port checks skipped")
    run.log(f"{len(run.findings)} finding(s)")
