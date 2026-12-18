"""What every test shares: its run (a test_runs row with a live log), its
findings, the status report that announces new ones, and the city's state
(is a patch run going on, is everything healthy)."""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from city.dispatcher.docker import service_of
from city.security import report

PROJECT = "city"
WORKDIR = Path(os.environ.get("CITY_TESTER_DIR", "/srv/city/tester"))
WEB = os.environ.get("CITY_WEB_URL", "http://web:3032/city")
SEVERITIES = ("critical", "high", "medium", "low", "info")
REPORTED = ("critical", "high", "medium")      # these go to the status repo
# Services the city runs all the time, and must be running and healthy.
SERVICES = ("db", "web", "dispatcher", "planner", "security", "tester")
# Behind a compose profile (local-model): checked only while it has a container.
OPTIONAL_SERVICES = ("ollama",)
PAUSED_KEY = "tests_paused"
DRILLS_OFF_KEY = "drills_off"


class Cancelled(Exception):
    """Tests were paused on the Security page: the run stops and cleans up."""


@dataclass
class Finding:
    key: str
    severity: str
    title: str
    detail: str = ""

    def row(self) -> dict:
        assert self.severity in SEVERITIES, self.severity
        return {"key": self.key, "severity": self.severity, "title": self.title, "detail": self.detail}


def now() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S")


class TestRun:
    """One run: its log goes to the database every few seconds, so the Security
    page follows it live."""

    __test__ = False      # not a pytest class

    def __init__(self, records, kind: str, trigger: str):
        self.records, self.kind, self.trigger = records, kind, trigger
        self.lines: list[str] = []
        self.summary: dict = {}
        self.findings: list[Finding] = []
        self.run_id: int | None = None
        self._flushed = 0.0

    async def start(self) -> TestRun:
        self.run_id = await self.records.test_start(self.kind, self.trigger)
        return self

    def log(self, line: str) -> None:
        for part in str(line).splitlines() or [""]:
            self.lines.append(f"{now()} {part}")
        del self.lines[:-2000]

    async def flush(self, force: bool = False) -> None:
        if self.run_id is None or (not force and time.monotonic() - self._flushed < 4):
            return
        self._flushed = time.monotonic()
        await self.records.test_update(self.run_id, "\n".join(self.lines), self.summary)

    def find(self, key: str, severity: str, title: str, detail: str = "") -> None:
        self.findings.append(Finding(key, severity, title, detail))
        self.log(f"finding ({severity}): {title}")

    async def finish(self, result: str | None = None) -> str:
        if result is None:
            result = "findings" if any(f.severity in REPORTED for f in self.findings) else "ok"
        self.summary.setdefault("findings", len(self.findings))
        if self.run_id is not None:
            await self.records.test_finish(self.run_id, result, self.summary, "\n".join(self.lines))
        return result


async def sync_findings(records, source: str, findings: list[Finding], *, scope: list[str] | None = None,
                        log=print, sender: str = "tester", wait: float = 0) -> dict:
    """Store a run's findings (resolving what it no longer finds), then announce
    the open Critical, High and Medium ones no report has named yet."""
    seen: dict[str, Finding] = {}
    for f in findings:
        seen.setdefault(f.key, f)
    result = await records.findings_sync(source, [f.row() for f in seen.values()], scope=scope)
    if result["new"]:
        log(f"{len(result['new'])} new finding(s)")
    if result["resolved"]:
        log(f"{result['resolved']} finding(s) resolved")
    result["report"] = await announce(records, log=log, sender=sender, wait=wait)
    return result


async def announce(records, *, log=print, sender: str = "tester", wait: float = 0) -> tuple[bool, str] | None:
    """One status report for every open Critical, High or Medium finding not yet
    reported. With wait, it waits that long for the push."""
    fresh = await records.findings_unreported(REPORTED)
    if not fresh:
        return None
    lines = [f"- {f['severity'].upper()} ({f['source']}): {f['title']}" for f in fresh[:30]]
    if len(fresh) > 30:
        lines.append(f"- and {len(fresh) - 30} more on the Security page")
    message = (f"The tester found {len(fresh)} new problem(s):\n" + "\n".join(lines)
               + "\nDetails and evidence: the Security page, Tests.")
    path = report.request("finding", message, sender=sender)
    if path is None:
        log("no status reporter: the findings stay on the Security page")
        return False, "no status reporter"
    await records.findings_mark_reported([f["id"] for f in fresh])
    log(f"status report requested for {len(fresh)} finding(s)")
    if wait:
        return await report.wait_pushed(path, wait)
    return True, "requested"


async def city_busy(records) -> str | None:
    """Why a drill or an attack scan must wait now, or None."""
    paused = await records.claims_paused()
    if paused and paused.get("reason") == "patching":
        return f"a patch run is going on ({paused.get('by')})"
    for t in await records.stasks_open():
        if t["kind"] in ("patch", "rollback") and t["status"] == "running":
            return f"a {t['kind']} is running"
        if t["kind"] == "backup" and t["status"] == "running":
            return "a database backup is running"
    return None


async def services_state(docker, project: str = PROJECT) -> dict[str, dict]:
    """{service: {status, health, restarts, started, id}} of the city's containers."""
    out: dict[str, dict] = {}
    for c in await docker.list(f"com.docker.compose.project={project}", all_=True):
        svc = service_of(c)
        if not svc:
            continue
        info = await docker.inspect(c["Id"]) or {}
        st = info.get("State") or {}
        out[svc] = {"id": c["Id"], "status": st.get("Status"), "health": (st.get("Health") or {}).get("Status"),
                    "restarts": info.get("RestartCount") or 0, "started": st.get("StartedAt"),
                    "exit": st.get("ExitCode")}
    return out


def unhealthy(state: dict[str, dict], services=SERVICES) -> list[str]:
    bad = []
    for svc in services:
        s = state.get(svc)
        if not s:
            bad.append(f"{svc}: no container")
        elif s["status"] != "running" or s["health"] not in ("healthy", None):
            bad.append(f"{svc}: {s['status']}" + (f", {s['health']}" if s["health"] else ""))
    return bad


async def wait_healthy(docker, timeout: float, services=SERVICES, log=None) -> tuple[bool, list[str]]:
    deadline = time.monotonic() + timeout
    bad: list[str] = []
    while time.monotonic() < deadline:
        bad = unhealthy(await services_state(docker), services)
        if not bad:
            return True, []
        await asyncio.sleep(3)
    if log:
        log("not healthy: " + "; ".join(bad))
    return False, bad
