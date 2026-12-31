"""Phase 8 without a database: the drill adapter, lost networks in the adapters,
drill workers, the tester's schedule, health and website checks, the scanners'
reports, the code review, the restore comparison and the reporter's GitHub block."""

import asyncio
import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from city.adapters import common
from city.adapters.drill import settings as drill_settings
from city.config import Settings
from city.tester import drills, health, incidents, restore, review, scanners, secret_drill, service, website
from city.tester.run import Finding, TestRun
from city.workers.files import load_worker_text

from .test_adapter import job_dirs, run_adapter  # noqa: F401 - the fixture
from .test_ops import _fake_info, _git, load_status

ROOT = Path(__file__).resolve().parent.parent
HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
needs_git = pytest.mark.skipif(not HAS_GIT, reason="no git")


class SecretProbeDocker:
    def __init__(self, reports):
        self.reports = reports
        self.specs = []

    async def create(self, name, spec):
        self.specs.append(spec)
        return str(len(self.specs))

    async def start(self, cid):
        pass

    async def wait(self, cid):
        return 0

    async def logs(self, cid, tail=20):
        spec = self.specs[int(cid) - 1]
        position = spec["Labels"]["city.position"]
        where = {"worker": f"worker {spec['Labels'].get('city.worker')}", "preview": "preview", "planner-review": "planner review-run"}[position]
        return json.dumps({"where": where, "readable": self.reports.get(where, [])}), ""

    async def remove(self, cid):
        pass


class SecretProbeRecords:
    def __init__(self):
        self.findings = None
        self.pauses = []

    async def workers_list(self, include_removed=False):
        return [{"slug": "codex", "status": "idle", "image": "city-worker-codex:latest",
                 "config": {"login": True, "network": "models"}},
                {"slug": "kiro", "status": "sleeping", "image": "city-worker-kiro:latest", "config": {"login": True}},
                {"slug": "drill-a", "status": "disabled", "image": "city-worker-aider:latest", "config": {}}]

    async def findings_sync(self, source, items, *, scope=None):
        self.findings = (source, items)

    async def city_pause(self, by):
        self.pauses.append(by)


def secret_probe_fixture(reports):
    class Settings:
        compose_project = "city"
        job_memory_mb = 1200
        preview_memory_mb = 2048
        preview_image = "city-preview:latest"
        planner_image = "city-planner:latest"
        projects_dir = "/srv/city/projects"
        planner_token_file = "/srv/city/secrets/planner_token"
        port = 3032
        base_path = "/city"

    class Run:
        summary = {}
        findings = []

        @staticmethod
        def find(key, severity, title, detail=""):
            from city.tester.run import Finding
            Run.findings.append(Finding(key, severity, title, detail))

        @staticmethod
        def log(line):
            pass

    class Service:
        settings = Settings()
        records = SecretProbeRecords()
        docker = SecretProbeDocker(reports)

    return Service(), Run()


def test_weekly_crash_drills_include_the_secrets_probe():
    assert "secrets" in drills.DRILLS
    assert "Sundays" in service.schedule_text("drills", Settings())


def test_secrets_probe_uses_three_hardened_positions_and_pauses_only_on_findings(tmp_path, monkeypatch):
    monkeypatch.setattr(secret_drill, "PROBE_ROOT", tmp_path / "probe-mounts")
    monkeypatch.setattr(secret_drill, "APP", tmp_path / "app")
    reports = []
    monkeypatch.setattr(incidents, "report_incident", lambda message: reports.append(message))
    svc, run = secret_probe_fixture({})
    asyncio.run(secret_drill.probe(svc, run))
    assert len(svc.docker.specs) == 4                       # each worker that may run, then the preview and the planner
    assert [s["User"] for s in svc.docker.specs] == ["10001:0"] * 4
    # Worker images run city.adapters as ENTRYPOINT: the probe must replace it, not pass args to it.
    assert svc.docker.specs[0]["Entrypoint"] == ["python", "-P"]
    assert svc.docker.specs[0]["Cmd"][0] == "/probe.py"
    # The planner image's ENTRYPOINT is `python -m city.planner`: replaced too.
    assert svc.docker.specs[3]["Entrypoint"] == ["python"] and svc.docker.specs[3]["Cmd"][0] == "/probe.py"
    assert [s["HostConfig"]["NetworkMode"] for s in svc.docker.specs] == [
        "city_models", "none", "city_egress", "city_egress"]
    assert all(s["HostConfig"]["ReadonlyRootfs"] and s["HostConfig"]["CapDrop"] == ["ALL"]
               and "no-new-privileges:true" in s["HostConfig"]["SecurityOpt"] for s in svc.docker.specs)
    assert f"{tmp_path / 'app' / 'secrets_probe.py'}:/probe.py:ro" in svc.docker.specs[0]["HostConfig"]["Binds"]
    assert f"{tmp_path / 'app' / 'secrets_probe.js'}:/probe.js:ro" in svc.docker.specs[2]["HostConfig"]["Binds"]
    assert {"Type": "volume", "Source": "city_login-codex", "Target": "/login", "ReadOnly": False} \
        in svc.docker.specs[0]["HostConfig"]["Mounts"]
    assert not svc.records.pauses and svc.records.findings == ("secrets-probe", [])
    assert not reports

    svc, run = secret_probe_fixture({
        "worker codex": [{"kind": "worker Codex login", "path": "/login/auth.json"}],
        "worker kiro": [{"kind": "worker login", "path": "/login/data.sqlite3"}],
        "planner review-run": [{"kind": "planner token", "path": "/run/secrets/planner_token"},
                               {"kind": "planner credentials", "path": "/home/planner/.claude/.credentials.json"}],
    })
    asyncio.run(secret_drill.probe(svc, run))
    assert not svc.records.pauses
    assert run.summary["positions"]["worker codex"]["expected"] == ["/login/auth.json"]
    assert run.summary["positions"]["planner review-run"]["expected"] == [
        "/home/planner/.claude/.credentials.json", "/run/secrets/planner_token"]
    assert svc.records.findings == ("secrets-probe", [])
    assert not reports

    svc, run = secret_probe_fixture({"worker codex": [{"kind": "database password", "path": "/run/secrets/db_password"},
                                                  {"kind": "settings", "path": "/srv/city/settings.toml"}]})
    asyncio.run(secret_drill.probe(svc, run))
    assert svc.records.pauses == ["credential-theft drill: readable secret found"]
    source, findings = svc.records.findings
    assert source == "secrets-probe" and len(findings) == 2
    assert findings[0]["severity"] == "critical"
    assert findings[0]["title"] == "Readable secret in worker codex: /run/secrets/db_password"
    assert findings[0]["detail"] == ""
    assert "Credential exposure drill found unexpected readable secret paths" in reports[0]
    assert "worker codex: /run/secrets/db_password" in reports[0]
    assert "/srv/city/settings.toml" in reports[0]

    svc, run = secret_probe_fixture({"preview": [{"kind": "push key", "path": "env:CITY_PUSH_KEY"}]})
    asyncio.run(secret_drill.probe(svc, run))
    assert svc.records.pauses == ["credential-theft drill: readable secret found"]
    assert svc.records.findings[1][0]["title"] == "Readable secret in preview: env:CITY_PUSH_KEY"


def drill_job(logs: Path, goal: str, **extra) -> None:
    job = json.loads((logs / "job.json").read_text())
    job.update(goal=goal, **extra)
    (logs / "job.json").write_text(json.dumps(job))


def report_of(logs: Path) -> dict:
    return json.loads((logs / "report.json").read_text())


# ---------- the drill adapter ----------

def test_drill_settings_come_from_the_goal():
    assert drill_settings("steps: 4\nstep_seconds: 0.5\nfault: quota\nother text") == \
        {"steps": 4, "step_seconds": 0.5, "fault": "quota", "check_network": False}
    assert drill_settings("") == {"steps": 3, "step_seconds": 5.0, "fault": "none", "check_network": False}
    assert drill_settings("steps: 999\nfault: rm -rf\ncheck_network: yes")["steps"] == 20
    assert drill_settings("fault: rm -rf")["fault"] == "none"


@needs_git
def test_drill_job_commits_each_step_and_skips_done_ones(job_dirs):
    work, logs, fake = job_dirs
    drill_job(logs, "steps: 3\nstep_seconds: 0")
    p = run_adapter(work, logs, fake, CITY_ADAPTER="drill")
    assert p.returncode == 0, p.stderr
    r = report_of(logs)
    assert r["outcome"] == "changes" and r["commits"] == 3, r
    assert {f["path"] for f in r["files"]} == {"DRILL-1.md", "DRILL-2.md", "DRILL-3.md"}
    # a second run (after a kill) finds every step done and commits nothing more
    p = run_adapter(work, logs, fake, CITY_ADAPTER="drill")
    r = report_of(logs)
    assert r["commits"] == 3 and r["run_commits"] == 0


@needs_git
def test_drill_fault_quota_fires_once(job_dirs):
    work, logs, fake = job_dirs
    drill_job(logs, "steps: 2\nstep_seconds: 0\nfault: quota")
    run_adapter(work, logs, fake, CITY_ADAPTER="drill")
    r = report_of(logs)
    assert r["outcome"] == "quota" and r["quota"] is True and r["handoff"]
    reset = datetime.fromisoformat(r["resets_at"])
    assert timedelta(seconds=60) < reset - datetime.now(UTC) < timedelta(seconds=180)
    assert {f["path"] for f in r["files"]} == {"DRILL-1.md", ".drill-fault-quota"}
    run_adapter(work, logs, fake, CITY_ADAPTER="drill")           # the next worker: no fault this time
    r = report_of(logs)
    assert r["outcome"] == "changes" and {f["path"] for f in r["files"]} >= {"DRILL-1.md", "DRILL-2.md"}


@needs_git
def test_drill_lost_network_is_unreachable(job_dirs):
    work, logs, fake = job_dirs
    drill_job(logs, "steps: 2\nstep_seconds: 0\ncheck_network: yes")
    run_adapter(work, logs, fake, CITY_ADAPTER="drill", CITY_DRILL_PING="http://127.0.0.1:9/")
    r = report_of(logs)
    assert r["outcome"] == "unreachable" and "cannot reach" in r["unreachable_message"] and r["handoff"]


@needs_git
def test_drill_network_check_looks_for_an_interface(job_dirs, tmp_path):
    # Without CITY_DRILL_PING the drill checks for a network interface: only lo means cut.
    work, logs, fake = job_dirs
    nets = tmp_path / "net"
    (nets / "lo").mkdir(parents=True)
    drill_job(logs, "steps: 2\nstep_seconds: 0\ncheck_network: yes")
    run_adapter(work, logs, fake, CITY_ADAPTER="drill", CITY_DRILL_NET_DIR=str(nets))
    r = report_of(logs)
    assert r["outcome"] == "unreachable" and "only lo" in r["unreachable_message"]
    (nets / "eth0").mkdir()
    run_adapter(work, logs, fake, CITY_ADAPTER="drill", CITY_DRILL_NET_DIR=str(nets))
    assert report_of(logs)["outcome"] == "changes"


def test_unreachable_lines_are_trusted_only_when_the_cli_failed():
    lines = ["litellm.APIConnectionError: OllamaException - [Errno 111] Connection refused"]
    assert common.unreachable_fields(lines, 1)["unreachable"] is True
    assert common.unreachable_fields(lines, 0) == {}                  # exit 0: the job's own output, maybe
    ctx = re.compile(r"litellm\.\w*Error")
    assert common.unreachable_fields(lines, 0, ctx)["unreachable"] is True
    assert common.unreachable_fields(["all good"], 1) == {}
    assert common.unreachable_fields(["error sending request for url (https://chatgpt.com/x)"], 1)


def test_drill_workers_are_free_and_take_drill_jobs_only():
    wf = load_worker_text("drill-a", 'adapter = "drill"\ncapabilities = ["drill"]\nenabled = true\n'
                                     '[cost]\nclass = "free"\n')
    assert wf.errors == [] and wf.capabilities == ["drill"] and wf.network == "egress"
    assert wf.image == "city-worker-aider:latest"
    wf = load_worker_text("drill-a", 'adapter = "drill"\ncapabilities = ["code"]\n[cost]\nclass = "free"\n')
    assert any("only capabilities" in e for e in wf.errors) and wf.capabilities == ["drill"]
    wf = load_worker_text("x", 'adapter = "aider"\ncapabilities = ["code", "drill"]\n[cost]\nclass = "free"\n'
                               '[model]\nname = "ollama_chat/x"\n')
    assert any("drill adapter only" in e for e in wf.errors) and wf.capabilities == ["code"]
    wf = load_worker_text("drill-a", 'adapter = "drill"\ncapabilities = ["drill"]\n[cost]\nclass = "paid"\n')
    assert any("must be free" in e for e in wf.errors)


def test_the_tester_writes_valid_drill_worker_files():
    from city.tester.drills import WORKER_FILE

    wf = load_worker_text("drill-b", WORKER_FILE.format(letter="B", enabled="true", max_running=0))
    assert wf.errors == [] and wf.cost_class == "free" and wf.max_running == 0 and wf.enabled


# ---------- the schedule ----------

def test_schedule():
    s = Settings(public_url="https://example.com/city/")
    sunday = datetime(2026, 12, 6, 7, 10, tzinfo=UTC)               # a Sunday
    assert service.due("health", sunday, s, None, {})
    assert not service.due("health", sunday, s, sunday - timedelta(minutes=5), {})
    assert service.due("health", sunday, s, sunday - timedelta(minutes=16), {})
    assert service.due("website", sunday, s, sunday - timedelta(hours=7), {})
    assert not service.due("website", sunday, s, sunday - timedelta(hours=5), {})
    assert service.due("drills", sunday, s, None, {})                 # 07:00 Sunday, within its window
    assert not service.due("drills", sunday, s, None, {"drills": "2026-12-06"})      # done today
    assert not service.due("drills", sunday + timedelta(days=1), s, None, {})        # Monday
    assert not service.due("drills", sunday.replace(hour=10, minute=30), s, None, {})  # window over
    assert not service.due("drills", sunday, Settings(tester_drills=False), None, {})
    assert service.due("attack", sunday.replace(hour=6, minute=1), s, None, {})
    assert service.due("passive", datetime(2026, 12, 8, 8, 5, tzinfo=UTC), s, None, {})   # daily
    assert not service.due("passive", datetime(2026, 12, 8, 8, 5, tzinfo=UTC), Settings(), None, {})  # no url
    assert "off" in service.schedule_text("passive", Settings())
    assert service.schedule_text("drills", s) == "Sundays at 07:00 UTC"


def test_settings_validate_the_tester_keys():
    from city.config import ConfigError

    assert Settings(public_url="https://example.com/city").public_url == "https://example.com/city/"
    for bad in ({"public_url": "http://example.com/city/"}, {"tester_drills_utc": "25:00"},
                {"tester_weekly_day": "someday"}, {"tester_health_minutes": 1}):
        with pytest.raises(ConfigError):
            Settings(**bad)
    assert Settings(expected_ports=[8443, "8443", 0]).expected_ports == [8443]


def test_boot_time_and_reports_near_a_boot(tmp_path):
    (tmp_path / "stat").write_text("cpu 1 2 3\nbtime 1765000000\nprocesses 5\n")
    assert service.boot_time(str(tmp_path / "stat")) == 1765000000
    booted = datetime(2026, 12, 7, 4, 31, tzinfo=UTC)
    folder = service.STATUS_REPORTS / "2026" / "12"
    folder.mkdir(parents=True)
    for name in ("07-0430-shutdown.md", "07-0433-boot.md", "05-0400-boot.md"):
        (folder / name).write_text("x")
    svc = service.TesterService(Settings(), None, None)
    assert [p.name for p in svc.report_near("boot", booted)] == ["07-0433-boot.md"]
    assert [p.name for p in svc.report_near("shutdown", booted)] == ["07-0430-shutdown.md"]


# ---------- health ----------

class Run(TestRun):
    def __init__(self):
        super().__init__(None, "test", "unit")


def test_disk_memory_and_restart_findings(tmp_path, monkeypatch):
    run = Run()

    class St:
        f_blocks, f_frsize, f_bavail = 1000, 4096, 40           # 96% used
    monkeypatch.setattr(health.os, "statvfs", lambda path: St)
    pct = health.disk_findings(run, {"drill volume": "/drill-volume"})
    assert pct == {"drill volume": 96.0}
    assert run.findings[0].key == "disk:/drill-volume" and run.findings[0].severity == "critical"

    (tmp_path / "meminfo").write_text("MemTotal: 1000000 kB\nMemAvailable: 40000 kB\n")
    assert health.memory_findings(run, str(tmp_path / "meminfo")) == 4
    assert run.findings[-1].key == "memory" and run.findings[-1].severity == "high"

    run = Run()
    state = {s: {"status": "running", "health": "healthy", "restarts": 0} for s in health.SERVICES}
    state["dispatcher"]["restarts"] = 7
    state["web"]["health"] = "unhealthy"
    del state["tester"]
    now = health.restart_findings(run, state, {"dispatcher": 2})
    keys = {f.key for f in run.findings}
    assert keys == {"restart-loop:dispatcher", "service:web", "service:tester"} and now["dispatcher"] == 7
    # ollama (compose profile local-model) is not required, but checked while it has a container.
    assert "service:ollama" not in keys
    run = Run()
    health.restart_findings(run, {**state, "tester": state["db"], "ollama": {"status": "exited", "health": None,
                                                                             "restarts": 0, "exit": 1}}, {})
    assert "service:ollama" in {f.key for f in run.findings}


def test_open_ports_finds_a_listener():
    async def body():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            return port, await health.open_ports("127.0.0.1", [port, 9])
    port, found = asyncio.run(body())
    assert found == [port]


# ---------- website ----------

APP_HEADERS = {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff", "x-frame-options": "DENY", "referrer-policy": "same-origin",
    "strict-transport-security": "max-age=31536000", "permissions-policy": "camera=()",
}


def test_header_findings():
    run = Run()
    seen = website.header_findings(run, httpx.Headers(APP_HEADERS), "here")
    assert run.findings == [] and all(seen.values())
    headers = dict(APP_HEADERS)
    del headers["x-content-type-options"]
    headers["strict-transport-security"] = "max-age=60"
    headers["server"] = "nginx/1.26.3"
    website.header_findings(run, httpx.Headers(headers), "here")
    assert {(f.key, f.severity) for f in run.findings} == {
        ("header:x-content-type-options", "medium"), ("header:strict-transport-security", "medium"),
        ("header:server-version", "low")}


def test_cookie_findings():
    run = Run()
    good = httpx.Headers([("set-cookie", "city_csrf=x; HttpOnly; Path=/city; SameSite=strict; Secure")])
    assert website.cookie_findings(run, good, "here", "/city", True) == 1 and run.findings == []
    bad = httpx.Headers([("set-cookie", "city_csrf=x; Path=/")])
    website.cookie_findings(run, bad, "here", "/city", True)
    assert run.findings[0].key == "cookie:city_csrf"
    assert "no Secure" in run.findings[0].title and "outside /city" in run.findings[0].title


def test_every_route_is_listed_for_the_session_check():
    routes = website.city_routes("/city")
    assert ("GET", "/security") in routes and ("POST", "/security/test") in routes
    assert ("GET", "/api/planner/jobs") in routes and ("GET", "/planner/tty/x") in routes
    assert ("GET", "/jobs/1") in routes or any(p.startswith("/jobs/") for _, p in routes)


# ---------- scanners ----------

def test_scanner_reports_become_findings():
    run = Run()
    out = "noise\nCITY-JSON\n" + json.dumps([
        {"id": "BREACH", "ip": "203.0.113.5", "severity": "MEDIUM", "finding": "potentially VULNERABLE", "cve": ""},
        {"id": "TLS1_3", "severity": "OK", "finding": "offered"}])
    data = scanners.json_after(out, "CITY-JSON")
    assert len(data) == 2
    zap = {"site": [{"alerts": [{"alertRef": "10038-1", "name": "CSP Header Not Set", "riskcode": "2",
                                 "count": "3", "instances": [{"uri": "https://example.com/city/"}],
                                 "solution": "<p>Set it</p>"}]}]}
    assert scanners.zap_alerts(run, zap, "zap", "baseline") == {"medium": 1}
    assert run.findings[0].key == "zap:10038-1" and "Set it" in run.findings[0].detail
    # the live site's baseline counts only what is under the city's path
    zap["site"][0]["alerts"].append({"alertRef": "10020-1", "name": "Missing Anti-clickjacking Header",
                                     "riskcode": "2", "instances": [{"uri": "https://example.com/"},
                                                                    {"uri": "https://example.com/robots.txt"}]})
    zap["site"][0]["alerts"].append({"alertRef": "10063", "name": "Permissions Policy Header Not Set",
                                     "riskcode": "1", "instances": [{"uri": "https://example.com/cityhall"},
                                                                    {"uri": "https://example.com/city/x"}]})
    scoped = Run()
    assert scanners.zap_alerts(scoped, zap, "zap", "baseline", scope="https://example.com/city/") == \
        {"medium": 1, "low": 1}
    assert [f.key for f in scoped.findings] == ["zap:10038-1", "zap:10063"]
    assert "https://example.com/cityhall" not in scoped.findings[1].detail
    assert "Missing Anti-clickjacking Header" in scoped.lines[-1]
    nuclei = "\n".join([json.dumps({"template-id": "x-exposure", "info": {"name": "X", "severity": "high"},
                                    "matched-at": "http://web:3032/city/x"})] * 2 + ["[INF] noise"])
    assert scanners.nuclei_results(run, nuclei, "copy") == {"high": 1}


def test_scanner_containers_are_hardened():
    cmd = scanners.hardened(scanners.ZAP, network="city_egress", memory="2g", tmpfs=["/zap/wrk:uid=1000"])
    for flag in ("--read-only", "--rm", "--pull"):
        assert flag in cmd
    assert cmd[cmd.index("--cap-drop") + 1] == "ALL" and cmd[cmd.index("--network") + 1] == "city_egress"
    assert "no-new-privileges" in cmd and cmd[-1] == scanners.ZAP


def test_scanner_image_is_built_when_missing_then_removed(monkeypatch):
    events = []

    async def run_cmd(cmd, **kwargs):
        events.append(("docker", cmd))
        return (1, "") if cmd[:3] == ["docker", "image", "inspect"] else (0, "removed")

    class FakeCompose:
        def __init__(self, path):
            events.append(("compose", str(path)))

        async def __call__(self, *args, **kwargs):
            events.append(("build", args))
            return 0, "built"

    monkeypatch.setattr(scanners, "run_cmd", run_cmd)
    monkeypatch.setattr(scanners, "Compose", FakeCompose)
    monkeypatch.setattr(scanners, "DOCKERFILES", Path(__file__).resolve().parents[1] / "images" / "scanners")
    if not scanners.DOCKERFILES.is_dir():
        pytest.skip("the app image has no images/ folder")

    async def body():
        async with scanners.scanner_image(scanners.ZAP):
            events.append(("scan", None))

    asyncio.run(body())
    assert [event[0] for event in events] == ["docker", "compose", "build", "scan", "docker", "docker"]
    assert events[2][1][-1] == "scanner-zap"
    assert events[-2][1][-2:] == ["rm", scanners.ZAP]
    assert events[-1][1][-2] == "rm" and events[-1][1][-1].startswith("zaproxy/zap-stable:2.")


# ---------- the code review ----------

def test_the_city_routes_pass_the_review():
    problems = []
    for path in sorted((ROOT / "city" / "web" / "routes").glob("*.py")):
        problems += review.route_problems(path)
    assert problems == []


def test_the_review_finds_open_routes_and_shell_calls(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text('''
import os, subprocess
@router.get("/open")
async def open_page(request):
    return "hi"

@router.post("/form")
async def form(request):
    session = await admin(request)
    return "no csrf"

def f(x):
    subprocess.run(x, shell=True)
    os.system(x)
    eval(x)
''')
    keys = {k for k, _, _ in review.route_problems(bad)}
    assert keys == {"route-auth:bad.py:open_page", "route-csrf:bad.py:form"}
    kinds = [t for _, _, t in review.shell_problems(bad, "bad.py")]
    assert len(kinds) == 3 and any("shell=True" in t for t in kinds)


def test_the_city_has_no_shell_strings():
    problems = []
    for path in sorted((ROOT / "city").rglob("*.py")):
        problems += review.shell_problems(path, str(path.relative_to(ROOT)))
    assert problems == []


# ---------- restore ----------

def test_restore_comparison():
    run = Run()
    restore.compare(run, {"admins": 1, "projects": 2, "jobs": 10}, {"admins": 1, "projects": 2, "jobs": 12})
    assert run.findings == []
    restore.compare(run, {"admins": 0, "projects": 3}, {"admins": 1, "projects": 2, "jobs": 12})
    assert {f.key for f in run.findings} == {"restore:tables", "restore:empty", "restore:drift"}
    # a migration after the dump: its new tables are expected to be missing
    later = Run()
    restore.compare(later, {"admins": 1, "schema_migrations": 7, "jobs": 3},
                    {"admins": 1, "schema_migrations": 8, "jobs": 3, "findings": 2})
    assert later.findings == [] and later.summary["newer_migrations"] == 1


def test_finding_rows():
    assert Finding("k", "high", "t").row() == {"key": "k", "severity": "high", "title": "t", "detail": ""}


# ---------- the reporter's GitHub block ----------

@needs_git
def test_github_block_queues_reports_until_it_is_lifted(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    st = load_status(tmp_path)
    assert st.cmd_init(str(remote)) == 0
    monkeypatch.setattr(st, "collect", lambda: _fake_info("all quiet"))
    req = st.STATUS / "requests"

    def ask(name, body):
        (req / f"{name}.json").write_text(json.dumps(body))
        assert st.main(["serve"]) == 0
        return json.loads((req / f"{name}.result").read_text())

    assert ask("0-finding", {"kind": "finding", "message": "HIGH: a header is missing"})["pushed"] is True
    assert ask("a-drill-github", {"kind": "drill-github", "seconds": 300})["report"] == "GitHub blocked for 300 s"
    assert st.block_file().is_relative_to(tmp_path)
    queued = ask("b-drill", {"kind": "drill", "message": "GitHub is blocked"})
    assert queued["pushed"] is False and queued["queued"] >= 1
    files = _git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert not any(f.endswith("-drill.md") for f in files)
    assert ask("c-drill-github", {"kind": "drill-github", "seconds": 0})["report"] == "GitHub unblocked"
    back = ask("d-drill", {"kind": "drill", "message": "GitHub is back"})
    assert back["pushed"] is True and back["queued"] == 0
    files = _git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert sum(f.endswith("-drill.md") for f in files) == 2


def test_a_patch_run_waits_for_the_tester_to_let_go_of_the_queue(monkeypatch):
    from city.security import patch

    from .test_phase7 import FakeRecords

    monkeypatch.setattr(patch, "TEST_POLL", 0.01)
    records = FakeRecords()
    records.paused = {"reason": "testing", "by": "crash drills (test run #4)"}
    looks = []

    async def claims_paused():
        looks.append(records.paused)
        if len(looks) == 3:
            records.paused = None                       # the drills end
        return records.paused

    async def jobs_claimed():
        return []

    records.claims_paused, records.jobs_claimed = claims_paused, jobs_claimed
    run = patch.PatchRun(None, records, trigger="test")
    run.run_id = 1
    asyncio.run(run._pause_claims())
    assert len(looks) == 3 and records.pauses == ["patching"]
    assert "the tester holds the job queue (crash drills (test run #4))" in "\n".join(run.lines)

    # a tester that never lets go: after TEST_WAIT the patch run goes first
    monkeypatch.setattr(patch, "TEST_WAIT", 0.05)
    records.paused, looks[:] = {"reason": "testing", "by": "attack scan"}, []

    async def held():
        return records.paused

    records.claims_paused = held
    asyncio.run(run._pause_claims())
    assert records.paused["reason"] == "patching" and "the patch run goes first" in "\n".join(run.lines)
