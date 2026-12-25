"""Phase 7: the security service, without Docker or PostgreSQL.

The image catalog from compose's config and the real Dockerfiles, Trivy's JSON,
release checks, the smoke tests, the nightly schedule, report requests, backups
pruning, and a patch run's decisions with a fake daemon: roll out, refuse, drop
an unchanged build, catch a broken image before the live site sees it, and roll
a service back when it fails after the rollout.
"""

import asyncio
import http.server
import json
import shutil
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from city.security import backup, compose, images, patch, releases, report, service, smoke, trivy

ROOT = Path(__file__).resolve().parent.parent
# The Dockerfiles are in the repo, not in the city-app image (a patch run's
# throwaway stack runs these tests there): the catalog tests need them.
needs_repo = pytest.mark.skipif(not (ROOT / "images" / "security" / "Dockerfile").is_file(),
                                reason="the repo's Dockerfiles are not here")


# ---------- the catalog ----------

def compose_config(root: Path = ROOT) -> dict:
    """What `docker compose config --format json` gives for the services that matter."""
    def built(dockerfile, image, **extra):
        return {"image": image, "build": {"context": str(root), "dockerfile": dockerfile}, **extra}
    return {"services": {
        "db": {"image": "city-db:latest", "build": {"context": str(root / "images" / "db"), "dockerfile": "Dockerfile"}},
        "web": built("Dockerfile", "city-app:latest"),
        "dispatcher": {"image": "city-app:latest"},
        "ollama": {"image": "city-ollama:latest", "build": {"context": str(root / "images" / "ollama"),
                                                            "dockerfile": "Dockerfile"}},
        "planner": built("images/planner/Dockerfile", "city-planner:latest"),
        "security": built("images/security/Dockerfile", "city-security:latest"),
        "worker-aider": built("images/worker-aider/Dockerfile", "city-worker-aider:latest", profiles=["workers"]),
        "worker-codex": built("images/worker-codex/Dockerfile", "city-worker-codex:latest", profiles=["workers"]),
        "worker-claude": built("images/worker-claude/Dockerfile", "city-worker-claude:latest", profiles=["workers"]),
        "worker-grok": built("images/worker-grok/Dockerfile", "city-worker-grok:latest", profiles=["workers"]),
        "worker-kiro": built("images/worker-kiro/Dockerfile", "city-worker-kiro:latest", profiles=["workers"]),
        "worker-copilot": built("images/worker-copilot/Dockerfile", "city-worker-copilot:latest", profiles=["workers"]),
        "worker-antigravity": built("images/worker-antigravity/Dockerfile", "city-worker-antigravity:latest",
                                    profiles=["workers"]),
        "preview": {"image": "city-preview:latest", "profiles": ["workers"],
                    "build": {"context": str(root / "images" / "preview"), "dockerfile": "Dockerfile"}},
        "tester": {"image": "city-security:latest"},
        "scanner-testssl": {"image": "city-scanner-testssl:latest", "profiles": ["scanners"],
                            "build": {"context": str(root / "images" / "scanners" / "testssl"), "dockerfile": "Dockerfile"}},
        "scanner-zap": {"image": "city-scanner-zap:latest", "profiles": ["scanners"],
                        "build": {"context": str(root / "images" / "scanners" / "zap"), "dockerfile": "Dockerfile"}},
        "scanner-nuclei": {"image": "city-scanner-nuclei:latest", "profiles": ["scanners"],
                           "build": {"context": str(root / "images" / "scanners" / "nuclei"), "dockerfile": "Dockerfile"}},
        "scanner-layout": {"image": "city-scanner-layout:latest", "profiles": ["scanners"],
                           "build": {"context": str(root / "images" / "scanners" / "layout"), "dockerfile": "Dockerfile"}},
    }}


@needs_repo
def test_the_catalog_of_city_images():
    cat = images.catalog(compose_config())
    assert [i.name for i in cat] == ["city-db", "city-app", "city-ollama", "city-planner", "city-worker-aider",
                                     "city-worker-codex", "city-worker-claude", "city-worker-grok", "city-worker-kiro", "city-worker-copilot", "city-worker-antigravity",
                                     "city-preview", "city-scanner-testssl", "city-scanner-zap",
                                     "city-scanner-nuclei", "city-scanner-layout", "city-security"]
    by = {i.name: i for i in cat}
    assert by["city-app"].services == ["web", "dispatcher"] and by["city-app"].build_service == "web"
    assert by["city-app"].base == "python:3.13-slim"                 # FROM base -> the stage's own base
    assert by["city-db"].base == "postgres:18" and by["city-db"].services == ["db"]
    assert by["city-ollama"].base == "debian:trixie-slim"
    assert by["city-ollama"].bases[0].startswith("ollama/ollama:")   # ARG in FROM, resolved
    assert by["city-worker-aider"].services == [] and by["city-worker-aider"].profiles == ["workers"]
    assert by["city-worker-aider"].base == "python:3.12-slim"
    assert set(by["city-security"].pins) >= {"TRIVY_VERSION", "DOCKER_VERSION", "COMPOSE_VERSION", "BUILDX_VERSION"}
    assert by["city-security"].pins["TRIVY_VERSION"] == "0.76.2"
    assert "CLAUDE_VERSION" in by["city-planner"].pins and "CODEX_VERSION" in by["city-worker-codex"].pins
    assert set(images.TOOL_CHECKS) | set(images.CANARY_IMAGES) == set(by)   # every image is tested somehow


def test_parse_dockerfile_stages_and_args():
    text = ("ARG V=1.2\nFROM example/tool:${V} AS src\nFROM python:3.13-slim AS base\nRUN true\n"
            "FROM base AS build\nFROM build\nARG X_VERSION=9\n")
    final, bases, pins = images.parse_dockerfile(text)
    assert final == "python:3.13-slim" and bases == ["example/tool:1.2", "python:3.13-slim"]
    assert pins == {"X_VERSION": "9"}


def test_an_image_on_an_older_base_is_outdated():
    assert not images.outdated_base(["a", "b", "mine"], ["a", "b"])
    assert images.outdated_base(["a", "old", "mine"], ["a", "b"])
    assert images.outdated_base(["a"], [])


# ---------- Trivy ----------

TRIVY_REPORT = {"Results": [
    {"Target": "python (debian 13)", "Class": "os-pkgs", "Type": "debian",
     "Packages": [{"Name": "openssl", "Version": "3.5.1"}, {"Name": "zlib", "Version": "1.3"}],
     "Vulnerabilities": [
         {"VulnerabilityID": "CVE-2026-0001", "PkgName": "openssl", "InstalledVersion": "3.5.1",
          "FixedVersion": "3.5.2", "Severity": "HIGH", "Title": "a bug"},
         {"VulnerabilityID": "CVE-2026-0002", "PkgName": "zlib", "InstalledVersion": "1.3", "Severity": "LOW"}]},
    {"Target": "usr/local/bin/codex", "Class": "lang-pkgs", "Type": "rustbinary",
     "Packages": [{"Name": "ring", "Version": "0.17"}],
     "Vulnerabilities": [{"VulnerabilityID": "GHSA-x", "PkgName": "ring", "InstalledVersion": "0.17",
                          "FixedVersion": "0.18", "Severity": "CRITICAL"}]},
    {"Target": "Python", "Class": "lang-pkgs", "Type": "python-pkg", "Packages": [{"Name": "h11", "Version": "0.1"}],
     "Vulnerabilities": [{"VulnerabilityID": "CVE-2026-0003", "PkgName": "h11", "InstalledVersion": "0.1",
                          "PkgPath": "usr/local/lib/python3.13/site-packages/h11-0.1.dist-info/METADATA",
                          "FixedVersion": "0.2", "Severity": "weird"},
                         {"VulnerabilityID": "CVE-2026-0004", "PkgName": "litellm", "InstalledVersion": "1.0",
                          "PkgPath": "opt/aider/lib/python3.12/site-packages/litellm-1.0.dist-info/METADATA",
                          "FixedVersion": "1.1", "Severity": "CRITICAL"},
                         {"VulnerabilityID": "CVE-2026-0005", "PkgName": "urllib3", "InstalledVersion": "2.7.0",
                          "FixedVersion": "2.8.0", "Severity": "MEDIUM"}]},
]}


def test_trivy_findings_and_what_a_rebuild_fixes():
    rows = trivy.findings(TRIVY_REPORT)
    by = {r["cve"]: r for r in rows}
    assert by["CVE-2026-0001"] == {"package": "openssl", "installed": "3.5.1", "fixed_in": "3.5.2",
                                   "cve": "CVE-2026-0001", "severity": "HIGH", "kind": "debian",
                                   "title": "a bug", "status": "open"}
    assert by["GHSA-x"]["status"] == "needs_approval"           # a pinned binary: bump the pin
    assert by["CVE-2026-0003"]["severity"] == "UNKNOWN"
    # aider-chat pins its dependencies; pip's bundled libraries come without a path
    assert (by["CVE-2026-0004"]["kind"], by["CVE-2026-0004"]["status"]) == ("python-pkg (aider pin)", "needs_approval")
    assert (by["CVE-2026-0005"]["kind"], by["CVE-2026-0005"]["status"]) == (trivy.PIP_BUNDLED, "needs_approval")
    assert trivy.counts(rows) == {"CRITICAL": 2, "HIGH": 1, "MEDIUM": 1, "LOW": 1, "UNKNOWN": 1}
    assert trivy.serious(rows) == 3 and trivy.serious(rows, rebuildable=True) == 1    # the pinned Critical ones
    assert sorted(r["cve"] for r in trivy.fixable(rows)) == ["CVE-2026-0001", "CVE-2026-0003"]
    assert ("debian", "zlib", "1.3") in trivy.packages(TRIVY_REPORT) and len(trivy.packages(TRIVY_REPORT)) == 4
    assert trivy.findings({}) == [] and trivy.packages({"Results": None}) == set()


# ---------- releases ----------

def test_release_versions_compare():
    assert releases.newer("0.77.0", "0.76.2") and releases.newer("0.172.1", "0.172.0")
    assert not releases.newer("0.76.2", "0.76.2") and not releases.newer("0.9.0", "0.10.0")
    assert releases.newer("2.1.400", "2.1.332") and not releases.newer("", "1.0")


@needs_repo
def test_every_pinned_version_is_compared_with_its_newest_release():
    for file in [ROOT / "Dockerfile", *(ROOT / "images").rglob("Dockerfile")]:
        _, _, pins = images.parse_dockerfile(file.read_text())
        assert set(pins) <= set(releases.SOURCES), file


def test_a_version_read_from_the_provider_s_own_file():
    import httpx

    answers = {"/m.json": httpx.Response(200, json={"version": "3.14.0"}, headers={"last-modified": "Tue, 22 Dec 2026 23:42:41 GMT"}),
               "/latest": httpx.Response(200, text="2.0.25\n"), "/page": httpx.Response(200, text="<html>")}

    async def go(path):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: answers[r.url.path])) as c:
            return await releases.latest(c, "file", "https://x.test" + path, "")
    assert asyncio.run(go("/m.json")) == ("3.14.0", datetime(2026, 12, 22, 23, 42, 41, tzinfo=UTC))
    assert asyncio.run(go("/latest")) == ("2.0.25", None)
    with pytest.raises(ValueError):
        asyncio.run(go("/page"))


def test_release_check_reports_the_cooldown(monkeypatch):
    out = {}

    class Records:
        async def release_save(self, tool, images_, installed, latest, at, ends, error=None):
            out[tool] = (installed, latest, ends, error)

    async def latest(client, source, where, prefix, daemon_version=""):
        if where == "aquasecurity/trivy":
            return "0.77.0", datetime(2026, 12, 1, tzinfo=UTC)
        if source == "daemon":
            return daemon_version, None
        raise OSError("offline")

    monkeypatch.setattr(releases, "latest", latest)
    imgs = [images.CityImage("city-security", ["security"], "security", Path("x"),
                             pins={"TRIVY_VERSION": "0.76.2", "DOCKER_VERSION": "29.10.1", "OTHER_VERSION": "1"})]
    rows = asyncio.run(releases.check(imgs, Records(), "29.11.0", log=lambda *_: None))
    assert out["Trivy"] == ("0.76.2", "0.77.0", datetime(2026, 12, 8, tzinfo=UTC), None)
    assert out["Docker CLI"][:2] == ("29.10.1", "29.11.0")
    assert [r["tool"] for r in rows] == ["Docker CLI", "Trivy"] and all(r["newer"] for r in rows)


# ---------- smoke tests ----------

class FakeCity(http.server.BaseHTTPRequestHandler):
    drop_header = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        headers = {"content-security-policy": "default-src 'self'", "x-content-type-options": "nosniff",
                   "x-frame-options": "DENY", "referrer-policy": "same-origin"}
        headers.pop(type(self).drop_header or "", None)
        routes = {
            "/city": (308, {"location": "/city/"}, b""),
            "/city/health": (200, {}, b'{"status": "ok", "db": "ok"}'),
            "/city/login": (303, {"location": "/city/"}, b""),
            "/city/": (200, headers, b'<form method="post"><input type="password" name="p"></form>'),
            "/city/static/htmx.min.js": (200, {}, b"x" * 5000),
        }
        code, extra, body = routes.get(self.path, (404, {}, b""))
        self.send_response(code)
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def fake_city():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCity)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/city"
    server.shutdown()
    FakeCity.drop_header = None


def test_smoke_tests_pass_on_a_good_site_and_catch_a_missing_header(fake_city, capsys):
    results = smoke.checks(fake_city)
    assert [ok for _, ok, _ in results] == [True, True, True, True], results
    assert smoke.main(fake_city) == 0 and "PASS" in capsys.readouterr().out
    FakeCity.drop_header = "x-frame-options"
    results = dict((n, (ok, d)) for n, ok, d in smoke.checks(fake_city))
    ok, detail = results["the login page renders with its security headers"]
    assert not ok and "missing headers: x-frame-options" in detail
    assert smoke.main(fake_city + "/nope") == 1


# ---------- schedule, reports, backups ----------

def test_the_nightly_window():
    at = "01:30"
    day = datetime(2026, 12, 7, tzinfo=UTC)
    assert not service.nightly_due(day.replace(hour=1, minute=29), at, None)
    assert service.nightly_due(day.replace(hour=1, minute=30), at, None)
    assert service.nightly_due(day.replace(hour=4, minute=29), at, "2026-12-06")
    assert not service.nightly_due(day.replace(hour=2), at, "2026-12-07")        # done tonight
    assert not service.nightly_due(day.replace(hour=4, minute=31), at, None)     # missed: next night


def test_report_requests_and_their_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "REQUESTS", tmp_path / "missing")
    assert report.request("incident", "x") is None
    assert asyncio.run(report.wait_pushed(None))[0] is False
    monkeypatch.setattr(report, "REQUESTS", tmp_path)
    path = report.request("patch-pre", "Rolling out web", "previous image")
    data = json.loads(path.read_text())
    assert data["kind"] == "patch-pre" and data["message"] == "Rolling out web" and data["from"] == "security"
    with pytest.raises(ValueError):
        report.request("anything", "x")
    path.with_suffix(".result").write_text(json.dumps({"pushed": True, "report": "reports/x.md"}))
    assert asyncio.run(report.wait_pushed(path, timeout=5)) == (True, "reports/x.md")
    other = report.request("patch-post", "done")
    pushed, why = asyncio.run(report.wait_pushed(other, timeout=0.1))
    assert not pushed and "did not answer" in why


def test_backups_keep_the_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUPS", tmp_path)
    for day in range(1, 18):
        (tmp_path / f"city-202612{day:02d}-013000.dump").write_bytes(b"PGDMP")
    (tmp_path / "notes.txt").write_text("kept")
    removed = backup.prune(14)
    assert removed == [f"city-202612{d:02d}-013000.dump" for d in (1, 2, 3)]
    assert len(list(tmp_path.glob("city-*.dump"))) == 14 and (tmp_path / "notes.txt").exists()


# ---------- a patch run, with a fake daemon ----------

class FakeDocker:
    def __init__(self):
        self.images: dict[str, dict] = {}
        self.broken: set[str] = set()      # image ids whose services never turn healthy
        self.running: dict[str, str] = {}  # service -> image id it runs
        self.checks: list[list[str]] = []
        self.n = 0

    def add(self, tag: str, layers: list[str]) -> str:
        self.n += 1
        iid = f"sha256:{self.n:064d}"
        self.images[tag] = {"Id": iid, "RootFS": {"Layers": layers}, "Config": {"User": "10001:0"}}
        return iid

    def resolve(self, ref):
        return self.images.get(ref) or next((i for i in self.images.values() if i["Id"] == ref), None)

    async def image_inspect(self, ref):
        return self.resolve(ref)

    async def image_tag(self, source, target):
        self.images[target] = self.resolve(source)

    async def image_remove(self, ref):
        return self.images.pop(ref, None) is not None

    async def pull(self, ref):
        pass

    async def service_containers(self, project, service, all_=False):
        return [{"Id": service}]

    async def inspect(self, cid):
        bad = self.running.get(cid) in self.broken
        return {"State": {"Status": "running", "Health": {"Status": "unhealthy" if bad else "healthy"}},
                "RestartCount": 0}

    async def create(self, name, spec):
        self.checks.append([spec["Image"], *spec["Entrypoint"], *spec["Cmd"]])
        return name

    async def start(self, cid):
        pass

    async def wait(self, cid, timeout=None):
        return 0

    async def logs(self, cid, tail="all"):
        return "ok 1.0\n", ""

    async def remove(self, cid):
        pass


class FakeRecords:
    def __init__(self, open_vulns=None):
        self.runs: dict[int, dict] = {}
        self.paused = None
        self.pauses = []
        self.open_vulns = open_vulns or {}
        self.updates = []
        self.state = {}

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value

    async def patch_start(self, trigger):
        rid = len(self.runs) + 1
        self.runs[rid] = {"trigger": trigger, "result": None}
        return rid

    async def patch_update(self, rid, items, log, result=None):
        self.runs[rid].update(images=json.loads(json.dumps(items)), log=log, finished=bool(result))
        if result:
            self.runs[rid]["result"] = result
        self.updates.append((json.loads(json.dumps(items)), log, result))

    async def vulns_open(self, component=None, severities=None, limit=500):
        return self.open_vulns.get(component, [])

    async def claims_pause(self, reason, by):
        self.paused = {"reason": reason, "by": by}
        self.pauses.append(reason)

    async def claims_resume(self):
        self.paused = None
        return True

    async def claims_paused(self):
        return self.paused

    async def jobs_claimed(self):
        return []


class FakeCompose:
    calls: list[list[str]] = []
    docker: FakeDocker = None

    def __init__(self, project_dir, files=None, project=None, env_file=None):
        self.dir, self.files, self.project = Path(project_dir), files or [Path(project_dir) / "compose.yaml"], project

    async def config(self):
        return compose_config()

    async def __call__(self, *args, timeout=600, log=None, env=None):
        args = list(args)
        type(self).calls.append(args)
        if "build" in args:
            override = json.loads(Path(self.files[-1]).read_text())["services"]
            for svc, spec in override.items():
                self.docker.add(spec["image"], ["new-base", f"{svc}-new"])
        if args[:1] == ["up"]:
            svc = args[-1]
            img = next(i for i in images.catalog(compose_config()) if svc in i.services)
            self.docker.running[svc] = self.docker.images[img.tag]["Id"]
        return 0, ""


@pytest.fixture
def fake_run(monkeypatch, tmp_path):
    if not (ROOT / "images" / "security" / "Dockerfile").is_file():
        pytest.skip("the repo's Dockerfiles are not here")
    docker = FakeDocker()
    FakeCompose.calls, FakeCompose.docker = [], docker
    reports = []
    scans = {}

    async def clean_clone(log=None):
        return tmp_path, "c0ffee" * 6 + "c0ff"

    async def scan_image(ref, timeout=0):
        return scans.get(ref, TRIVY_REPORT)

    def request(kind, message, rollback=None):
        reports.append((kind, message))
        return tmp_path / f"{len(reports)}.json"

    async def wait_pushed(path, timeout=120):
        return fake_run_state["pushed"], "pushed" if fake_run_state["pushed"] else "github down"

    fake_run_state = {"pushed": True, "canary": (True, "ok"), "smoke": (True, "smoke tests passed"), "cmds": []}

    async def canary(self, compose, img, candidate):
        return fake_run_state["canary"]

    async def web_smoke(self):
        return fake_run_state["smoke"]

    async def run(cmd, **kw):            # docker build of the drill's broken image, the cleanup
        fake_run_state["cmds"].append(cmd)
        fake_run_state["containers_then"] = len(docker.checks)
        if "--help" in cmd:
            return 0, "  --max-used-space bytes   Keep data up to this amount\n  --keep-storage bytes\n"
        return 0, "Total reclaimed space: 1GB"

    monkeypatch.setattr(patch, "run", run)
    monkeypatch.setattr(patch, "clean_clone", clean_clone)
    monkeypatch.setattr(patch, "Compose", FakeCompose)
    monkeypatch.setattr(patch, "WORKDIR", tmp_path)
    (tmp_path / "build").mkdir()
    monkeypatch.setattr(patch.trivy, "scan_image", scan_image)
    monkeypatch.setattr(patch.report, "request", request)
    monkeypatch.setattr(patch.report, "wait_pushed", wait_pushed)
    monkeypatch.setattr(patch.PatchRun, "canary", canary)
    monkeypatch.setattr(patch.PatchRun, "web_smoke", web_smoke)
    monkeypatch.setattr(patch.WebProbe, "start", lambda self: None)
    for tag in ("city-db:latest", "city-app:latest", "city-ollama:latest", "city-planner:latest",
                "city-worker-aider:latest", "city-worker-codex:latest", "city-security:latest"):
        docker.add(tag, ["base", tag])
    for base in ("postgres:18", "python:3.13-slim", "debian:trixie-slim", "python:3.12-slim"):
        docker.add(base, ["base"])                                    # every image is on its current base
    return docker, reports, scans, fake_run_state


def run_patch(docker, records=None, **kw):
    records = records or FakeRecords()
    run = patch.PatchRun(docker, records, trigger="test", **kw)
    result = asyncio.run(run.run())
    return result, records.runs[run.run_id], records


def test_long_patch_step_flushes_log_and_image_progress_before_finishing(monkeypatch):
    monkeypatch.setattr(patch, "FLUSH_INTERVAL", 0.01)
    records = FakeRecords()

    async def long_step(run):
        run.items.append({"image": "city-app", "result": "building"})
        run.log("building city-app")
        await asyncio.sleep(0.04)
        assert any(items == [{"image": "city-app", "result": "building"}]
                   and "building city-app" in log and result is None
                   for items, log, result in records.updates)
        return "ok"

    async def body():
        run = patch.PatchRun(None, records, trigger="test")
        monkeypatch.setattr(run, "_run", lambda: long_step(run))
        assert await run.run() == "ok"

    asyncio.run(body())


def test_running_patch_page_refreshes_image_progress_and_log(client):
    templates = client.app.app.state.inner.state.templates
    template = templates.env.get_template("security_run.html")
    run = {
        "id": 64, "trigger": "nightly", "started_at": datetime.now(UTC), "finished_at": None, "result": None,
        "images": [{"image": "city-app", "services": ["web"], "reasons": ["new base"], "result": "building"}],
        "log": "12:00:00 building city-app",
    }
    context = {"admin": "alice", "csrf": "csrf",
               "request": SimpleNamespace(url=SimpleNamespace(path="/city/security/runs/64")),
               "results": {}, "run": run}

    page = template.render(**context)
    assert 'id="patch-run-live" hx-get="/city/security/runs/64"' in page
    assert 'hx-select="#patch-run-live"' in page and 'hx-trigger="every 5s"' in page
    assert "building city-app" in page and "building" in page

    run["images"] = [{"image": "city-app", "services": ["web"], "reasons": ["new base"], "result": "testing"}]
    run["log"] = "12:00:00 building city-app\n12:00:05 candidate passed"
    refreshed = template.render(**context)
    assert "candidate passed" in refreshed and "testing" in refreshed


def test_security_live_fragment_links_to_unattached_patch_run(client):
    fragment = client.app.app.state.inner.state.templates.env.get_template("partials/security_live.html").render(
        base_path="/city", csrf="csrf", v={
            "paused": None, "runs": [{"id": 64, "result": None}], "tasks_open": [],
            "task_names": {"scan": "Scan now", "patch": "Patch now", "backup": "Back up now"},
            "nightly": datetime.now(UTC), "auto_patch": False, "vm": None, "vm_at": None, "tasks": [],
        })
    assert 'id="security-live" hx-get="/city/security/live" hx-trigger="every 5s"' in fragment
    assert 'href="/city/security/runs/64">Follow patch run #64</a>' in fragment
    assert "Nothing running." not in fragment


def ups(calls):
    return [c[-1] for c in calls if c[:1] == ["up"]]


def test_nothing_to_patch(fake_run):
    docker, reports, _, _ = fake_run
    result, run, _ = run_patch(docker)
    assert result == "nothing" and run["images"] == [] and not ups(FakeCompose.calls) and not reports
    # cleanup always runs: image prune and builder prune, but NOT the docker build / drill commands
    cleanup_cmds = [c for c in fake_run[3]["cmds"] if c[:2] in (["docker", "image"], ["docker", "builder"],
                                                                  ["docker", "buildx"])]
    build_cmds = [c for c in fake_run[3]["cmds"] if c[:2] not in (["docker", "image"], ["docker", "builder"],
                                                                    ["docker", "buildx"])]
    assert not build_cmds                                    # nothing built, only cleanup
    assert any(c[:3] == ["docker", "image", "prune"] for c in cleanup_cmds)
    assert "nothing to patch" in run["log"] and "clean clone of the repo at c0ffeec0ff" in run["log"]


def test_an_outdated_base_is_rebuilt_tested_and_rolled_out(fake_run):
    docker, reports, scans, state = fake_run
    docker.add("python:3.13-slim", ["base2"])            # the registry has a newer python base
    old_app = docker.images["city-app:latest"]["Id"]
    result, run, records = run_patch(docker)
    assert result == "ok", run["log"]
    names = [i["image"] for i in run["images"]]
    assert names == ["city-app", "city-planner", "city-worker-codex", "city-security"]   # on python:3.13-slim
    app = run["images"][0]
    assert app["reasons"] == ["newer base image python:3.13-slim"] and app["result"] == "rolled_out"
    assert ups(FakeCompose.calls) == ["web", "dispatcher", "planner", "tester"]   # the security service: by helper
    builds = [c for c in FakeCompose.calls if "build" in c]
    assert builds[0] == ["--profile", "workers", "--profile", "scanners", "build", "--pull", "--no-cache", "web"]
    assert docker.images["city-app:previous"]["Id"] == old_app
    assert docker.images["city-app:latest"]["RootFS"]["Layers"] == ["new-base", "web-new"]
    assert "city-app:candidate" not in docker.images
    assert records.pauses == ["patching"] and records.paused is None             # claims paused, then resumed
    assert [k for k, _ in reports] == ["patch-pre", "patch-post"]
    assert "city-app (newer base image python:3.13-slim) -> web, dispatcher" in reports[0][1]
    assert state["cmds"][-2:] == [["docker", "image", "prune", "-f"],                   # old layers go
                                  ["docker", "builder", "prune", "-af", "--max-used-space", "4gb"]]
    assert "image prune: Total reclaimed space: 1GB" in run["log"]
    sec = run["images"][3]
    assert sec["result"] == "self_update_started"
    assert docker.checks[-1][:3] == ["city-security:previous", "city-security", "self-update"]
    # the helper comes last: after the cleanup, and the run is recorded as finished first
    assert state["containers_then"] < len(docker.checks)
    assert run["result"] == "ok" and run["finished"]


def test_a_newer_base_of_an_earlier_stage_rebuilds_too(fake_run):
    """Node.js is copied from its own image into the workers': the final image has none of its layers."""
    docker, *_ = fake_run
    docker.add("node:24-trixie-slim", ["node1"])
    records = FakeRecords()
    assert run_patch(docker, records)[0] == "nothing"                 # the first look is only the reference
    seen = records.state["stage_bases"]["city-worker-codex"]
    assert set(seen) == {"node:24-trixie-slim"}
    assert run_patch(docker, records)[0] == "nothing"
    docker.add("node:24-trixie-slim", ["node2"])
    result, run, _ = run_patch(docker, records)
    assert result == "ok", run["log"]
    assert [i["image"] for i in run["images"]] == ["city-worker-aider", "city-worker-codex"]
    assert all(i["reasons"] == ["newer base image node:24-trixie-slim"] for i in run["images"])
    assert records.state["stage_bases"]["city-worker-codex"] != seen
    again = run_patch(docker, records)[1]                             # and only once (the fake build's own base moved)
    assert not any("node:" in r for i in again["images"] for r in i["reasons"])


def test_a_broken_web_image_is_caught_before_the_live_site(fake_run):
    docker, reports, _, state = fake_run
    state["canary"] = (False, "smoke tests failed on the throwaway stack")
    live = docker.images["city-app:latest"]["Id"]
    result, run, records = run_patch(docker, drill_break="web")
    assert result == "rolled_back", run["log"]
    app = run["images"][0]
    assert app["image"] == "city-app" and "drill: the candidate is broken on purpose" in app["reasons"]
    assert app["result"] == "rolled_back" and "the running image stays" in app["why"]
    assert ups(FakeCompose.calls) == [] and docker.images["city-app:latest"]["Id"] == live   # never touched
    assert "city-app:candidate" not in docker.images and not records.pauses
    assert [k for k, _ in reports] == ["incident"]


def test_a_service_failing_after_the_rollout_goes_back(fake_run):
    docker, reports, _, _ = fake_run
    docker.add("debian:trixie-slim", ["base3"])           # ollama's base moved
    old = docker.images["city-ollama:latest"]["Id"]
    real_add = docker.add

    def add(tag, layers):                                 # the new ollama build never turns healthy
        iid = real_add(tag, layers)
        if tag == "city-ollama:candidate":
            docker.broken.add(iid)
        return iid

    docker.add = add
    result, run, records = run_patch(docker)
    assert result == "rolled_back", run["log"]
    item = run["images"][0]
    assert item["image"] == "city-ollama" and item["result"] == "rolled_back"
    assert "ollama failed after the rollout: not healthy" in item["why"]
    assert ups(FakeCompose.calls) == ["ollama", "ollama"]            # the new image, then back
    assert docker.images["city-ollama:latest"]["Id"] == old and docker.running["ollama"] == old
    assert records.paused is None
    assert [k for k, _ in reports] == ["patch-pre", "incident", "patch-post"]     # the failure, then the result
    assert ["city-ollama:candidate", "ollama", "--version"] in docker.checks   # its tool check passed first


def test_a_build_with_more_serious_findings_is_refused(fake_run):
    docker, reports, scans, _ = fake_run
    docker.add("postgres:18", ["base4"])
    worse = json.loads(json.dumps(TRIVY_REPORT))
    worse["Results"][0]["Vulnerabilities"].append(
        {"VulnerabilityID": "CVE-2026-9999", "PkgName": "libpq", "InstalledVersion": "1", "Severity": "CRITICAL"})
    scans["city-db:candidate"] = worse
    result, run, _ = run_patch(docker)
    assert result == "refused" and run["images"][0]["result"] == "refused"
    assert not ups(FakeCompose.calls) and "city-db:candidate" in docker.images   # kept for a look


def test_a_newer_pip_bundling_flagged_libraries_is_not_a_reason_to_refuse(fake_run):
    docker, reports, scans, _ = fake_run
    docker.add("python:3.13-slim", ["base2"])
    newer = json.loads(json.dumps(TRIVY_REPORT))
    newer["Results"][2]["Vulnerabilities"] += [         # pip's vendor.txt: no path
        {"VulnerabilityID": f"CVE-2026-80{i}", "PkgName": "urllib3", "InstalledVersion": "2.7.0",
         "FixedVersion": "2.8.0", "Severity": "HIGH"} for i in range(3)]
    scans["city-app:candidate"] = newer
    result, run, _ = run_patch(docker, only=["city-app"])
    assert result == "ok" and run["images"][0]["result"] == "rolled_out", run["log"]
    assert "+3 of them in pinned tools or libraries bundled in pip" in run["log"]


def test_fixable_findings_rebuild_but_the_same_packages_roll_out_nothing(fake_run):
    docker, reports, _, _ = fake_run
    records = FakeRecords({"image:city-worker-codex": trivy.findings(TRIVY_REPORT)})
    result, run, _ = run_patch(docker, records)
    assert result == "nothing"
    item = run["images"][0]
    assert item["image"] == "city-worker-codex" and item["reasons"] == ["2 fixable findings"]
    assert item["result"] == "unchanged" and "cool-down" in item["why"]
    assert "city-worker-codex:candidate" not in docker.images and not reports


def test_a_critical_python_fix_skips_the_pip_cooldown(fake_run):
    docker, _, scans, _ = fake_run
    critical = [{"package": "h11", "installed": "0.1", "fixed_in": "0.2", "cve": "CVE-1", "severity": "CRITICAL",
                 "kind": "python-pkg", "status": "open"}]
    newer = json.loads(json.dumps(TRIVY_REPORT))
    newer["Results"][2]["Packages"] = [{"Name": "h11", "Version": "0.2"}]
    scans["city-worker-aider:candidate"] = newer
    result, run, _ = run_patch(docker, FakeRecords({"image:city-worker-aider": critical}))
    assert result == "ok", run["log"]
    build = next(c for c in FakeCompose.calls if "build" in c)
    assert build[-3:] == ["--build-arg", "PIP_UPLOADED_PRIOR_TO=", "worker-aider"]
    assert run["images"][0]["result"] == "rolled_out" and not ups(FakeCompose.calls)   # no service runs it


def test_a_rollout_waits_for_its_preflight_report(fake_run):
    docker, reports, _, state = fake_run
    state["pushed"] = False
    docker.add("python:3.12-slim", ["base5"])
    result, run, records = run_patch(docker)
    assert result == "failed" and run["images"][0]["result"] == "postponed"
    assert "postponed: the pre-flight report was not pushed (github down)" in run["log"]
    assert not ups(FakeCompose.calls) and not records.pauses


def test_the_web_rollout_runs_the_smoke_tests(fake_run):
    docker, reports, _, state = fake_run
    state["smoke"] = (False, "smoke tests: health: 500")
    docker.add("python:3.13-slim", ["base6"])
    result, run, _ = run_patch(docker, only=["web"])
    assert result == "rolled_back" and [i["image"] for i in run["images"]] == ["city-app"]
    assert ups(FakeCompose.calls) == ["web", "web"]                   # web went back; dispatcher never moved
    assert run["images"][0]["why"].startswith("web failed after the rollout: smoke tests: health: 500")


@pytest.mark.skipif(not shutil.which("git"), reason="no git")
def test_builds_come_from_a_clean_clone_of_head(tmp_path, monkeypatch):
    app = tmp_path / "app"
    app.mkdir()
    git = ["git", "-C", str(app), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(app)], check=True)
    (app / "compose.yaml").write_text("services: {}\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "one"], check=True)
    (app / "compose.yaml").write_text("half-done change\n")        # never built
    (app / ".env").write_text("CITY_PORT=3032\n")                   # git-ignored, copied
    monkeypatch.setattr(compose, "APP", app)
    monkeypatch.setattr(compose, "WORKDIR", tmp_path / "security")
    src, sha = asyncio.run(compose.clean_clone())
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert sha == head and src == tmp_path / "security" / "build" / "src"
    assert (src / "compose.yaml").read_text() == "services: {}\n" and (src / ".env").read_text() == "CITY_PORT=3032\n"
    # the repo belongs to the city user: safe.directory comes from a global config file,
    # which reaches the upload-pack of a local clone (`git -c` does not)
    assert f"directory = {app}/.git" in (src.parent / "gitconfig").read_text()
    asyncio.run(compose.clean_clone())                               # a second run starts afresh


def test_the_new_security_container_records_its_self_update_when_the_helper_is_done(tmp_path, monkeypatch):
    monkeypatch.setattr(patch, "SELF_UPDATE_FILE", tmp_path / "self-update.json")

    class Records:
        def __init__(self):
            self.run = {"id": 6, "result": "ok", "log": "12:00:00 a helper replaces this service now",
                        "images": [{"image": "city-security", "result": "self_update_started"}]}

        async def patch_run(self, rid):
            return self.run if rid == 6 else None

        async def patch_update(self, rid, images, log, result=None):
            self.run.update(images=images, log=log, result=result or self.run["result"])

        async def stask_claim(self, kinds, *, exclude_requested_by=(), only_requested_by=()):
            return None

        async def state_get(self, key):
            return {"date": datetime.now(UTC).date().isoformat()}       # tonight is done

    records = Records()
    svc = service.SecurityService(type("S", (), {"security_nightly_utc": "01:30"})(), records, None)
    assert asyncio.run(svc.step()) is False                              # nothing yet: the helper is still at work
    patch.SELF_UPDATE_FILE.write_text(json.dumps(
        {"run": "6", "ok": True, "log": ["compose up: exit 0", "new security container: running, healthy"]}))
    asyncio.run(svc.step())
    assert records.run["images"][0]["result"] == "rolled_out" and records.run["result"] == "ok"
    assert "security: new security container: running, healthy" in records.run["log"]
    assert not patch.SELF_UPDATE_FILE.exists()
    # a helper that had to go back: the run says so
    records.run["images"][0]["result"] = "self_update_started"
    patch.SELF_UPDATE_FILE.write_text(json.dumps({"run": "6", "ok": False, "log": ["back on the previous image"]}))
    asyncio.run(svc.step())
    assert records.run["images"][0]["result"] == "rolled_back" and records.run["result"] == "rolled_back"


def test_image_option_builds_a_never_built_image(fake_run):
    docker, reports, _, _ = fake_run
    docker.images.pop("city-worker-codex:latest")
    # Without --image, an unbuilt image is skipped
    result, run, _ = run_patch(docker)
    assert result == "nothing" and run["images"] == []
    # With --image, a never-built image is built, scanned (candidate only), tool-checked, and tagged :latest
    result, run, _ = run_patch(docker, only=["city-worker-codex"])
    assert result == "ok", run["log"]
    assert "city-worker-codex:latest" in docker.images
    assert "city-worker-codex:previous" not in docker.images
    assert "city-worker-codex:candidate" not in docker.images
    item = run["images"][0]
    assert item["image"] == "city-worker-codex" and item["reasons"] == ["not built yet"]
    assert item["result"] == "rolled_out" and item["previous"] is None
    assert "before" not in item["findings"] and "CRITICAL" in item["findings"]["after"]
    assert ["city-worker-codex:candidate", "codex", "--version"] in docker.checks
    # Also works by build service name (worker-*)
    docker.images.pop("city-worker-codex:latest")
    result, run, _ = run_patch(docker, only=["worker-codex"])
    assert result == "ok" and "city-worker-codex:latest" in docker.images


@pytest.mark.skipif(not shutil.which("git"), reason="no git")
def test_city_app_adapter_change_rebuilds_existing_worker_images(fake_run, tmp_path, monkeypatch):
    docker, _, _, state = fake_run
    docker.images.pop("city-worker-codex:latest")       # only city-worker-aider exists; codex was never built
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "city" / "adapters").mkdir(parents=True)
    (repo / "city" / "web").mkdir(parents=True)
    (repo / "city" / "adapters" / "aider.py").write_text("v = 1\n")
    (repo / "city" / "web" / "app.py").write_text("w = 1\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "v1"], check=True)
    c1 = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    (repo / "city" / "web" / "app.py").write_text("w = 2\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "web only"], check=True)
    c_web = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    (repo / "city" / "adapters" / "aider.py").write_text("v = 2\n")
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "adapter change"], check=True)
    c2 = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    head = {"sha": c2}

    async def fake_clone(log=None):
        return repo, head["sha"]

    monkeypatch.setattr(patch, "clean_clone", fake_clone)

    meta = {}
    orig_create = docker.create

    async def create(name, spec):
        meta[name] = (spec["Image"], list(spec["Entrypoint"]) + list(spec["Cmd"]))
        return await orig_create(name, spec)

    async def logs(cid, tail="all"):
        img, cmd = meta.get(cid, ("", []))
        if img == "city-app:latest" and cmd == ["cat", "/app/build.json"]:
            return json.dumps({"commit": c1}), ""
        return "ok 1.0\n", ""

    monkeypatch.setattr(docker, "create", create)
    monkeypatch.setattr(docker, "logs", logs)

    # 1. Commit touches only city/web/: worker images are NOT rebuilt
    head["sha"] = c_web
    result, run, _ = run_patch(docker, force=True, only=["city-app"])
    assert result == "ok" and [i["image"] for i in run["images"]] == ["city-app"]

    # 2. Commit touches city/adapters/ AND city-app fails rollout: worker images are NOT rebuilt
    head["sha"] = c2
    state["smoke"] = (False, "smoke tests: 500")
    result, run, _ = run_patch(docker, force=True, only=["city-app"])
    assert result == "rolled_back" and [i["image"] for i in run["images"]] == ["city-app"]
    assert "city-worker-aider:previous" not in docker.images

    # 3. Commit touches city/adapters/ AND city-app rolls out: existing worker images rebuild AFTER city-app
    state["smoke"] = (True, "smoke tests passed")
    FakeCompose.calls.clear()
    old_aider = docker.images["city-worker-aider:latest"]["Id"]
    result, run, _ = run_patch(docker, force=True, only=["city-app"])
    assert result == "ok", run["log"]
    assert [i["image"] for i in run["images"]] == ["city-app", "city-worker-aider"]
    assert run["images"][1]["reasons"] == ["city/adapters changed"]
    assert run["images"][1]["result"] == "rolled_out"
    assert docker.images["city-worker-aider:previous"]["Id"] == old_aider
    assert "city-worker-codex:latest" not in docker.images       # never built -> stayed unbuilt
    assert ["city-worker-aider:candidate", "/opt/aider/bin/aider", "--version"] in docker.checks
    # Ordering: city-app rolled out (web, dispatcher up) BEFORE worker-aider was built
    up_disp = next(i for i, c in enumerate(FakeCompose.calls) if c[:1] == ["up"] and c[-1] == "dispatcher")
    build_aider = next(i for i, c in enumerate(FakeCompose.calls) if "build" in c and c[-1] == "worker-aider")
    assert up_disp < build_aider


def test_security_service_records_worker_rebuild_outcome(fake_run, monkeypatch):
    docker, _, _, _ = fake_run

    class Records(FakeRecords):
        def __init__(self):
            super().__init__()
            self.state = {
                "worker_image_rebuilds": {
                    "images": {"city-worker-aider": {"hash": "abcd", "task_id": 11, "status": "requested"}}
                }
            }
            self.tasks = {11: {"id": 11, "kind": "patch", "options": {"force": True, "only": ["city-worker-aider"]},
                               "requested_by": "dispatcher", "status": "running", "error": None}}
            self.finished = []

        async def state_get(self, key):
            return self.state.get(key)

        async def state_set(self, key, value):
            self.state[key] = value

        async def stask_get(self, tid):
            return self.tasks.get(tid)

        async def stask_finish(self, tid, ok, err=None):
            self.tasks[tid]["status"] = "done" if ok else "failed"
            self.tasks[tid]["error"] = err
            self.finished.append((tid, ok, err))

        async def stasks_interrupted(self, kinds, who="the security service"):
            self.tasks[11]["status"] = "failed"
            self.tasks[11]["error"] = f"interrupted by a restart of {who}"
            return 1

        async def patch_interrupted(self):
            return 0

    records = Records()
    settings = type("S", (), {"security_require_report": False, "security_nightly_utc": "03:30"})()
    svc = service.SecurityService(settings, records, docker)

    # Tool check fails -> rolled_back -> recorded as failed in city_state
    async def fail_check(self, img, candidate):
        return False, "check failed: aider --version"

    monkeypatch.setattr(patch.PatchRun, "tool_checks", fail_check)
    asyncio.run(svc.do(records.tasks[11]))
    entry = records.state["worker_image_rebuilds"]["images"]["city-worker-aider"]
    assert entry["status"] == "failed" and "check failed: aider --version" in entry["error"]
    assert entry["run_id"] == 1

    # Interrupted during restart -> recover() marks requested entry as failed
    records.state["worker_image_rebuilds"]["images"]["city-worker-aider"] = {
        "hash": "abcd", "task_id": 11, "status": "requested"
    }
    asyncio.run(svc.recover())
    entry = records.state["worker_image_rebuilds"]["images"]["city-worker-aider"]
    assert entry["status"] == "failed" and "interrupted" in entry["error"]

    # Succeeds on retry -> status becomes done and error is cleared
    monkeypatch.setattr(patch.PatchRun, "tool_checks", lambda self, img, c: asyncio.sleep(0, result=(True, "ok")))
    monkeypatch.setattr(service.scan, "scan", lambda *a, **kw: asyncio.sleep(0, result={}))
    records.state["worker_image_rebuilds"]["images"]["city-worker-aider"] = {
        "hash": "abcd", "task_id": 11, "status": "requested"
    }
    asyncio.run(svc.do(records.tasks[11]))
    entry = records.state["worker_image_rebuilds"]["images"]["city-worker-aider"]
    assert entry["status"] == "done" and "error" not in entry
