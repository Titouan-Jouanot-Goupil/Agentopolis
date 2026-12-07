"""ops/: secret scanning, the pre-push hook and the status reporter."""

import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import shutil

import pytest

OPS = Path(__file__).resolve().parent.parent / "ops"
if not OPS.is_dir():  # the web image ships city/ and tests/ only
    pytest.skip("ops/ not present", allow_module_level=True)
sys.path.insert(0, str(OPS))
needs_git = pytest.mark.skipif(not (shutil.which("git") and shutil.which("ssh-keygen")), reason="git/ssh-keygen missing")
import secretscan  # noqa: E402

# Built at run time so this file never contains a token-shaped string.
FAKE_GH = "ghp_" + "A1b2C3d4" * 5
FAKE_SK = "sk-ant-" + "x9" * 15
FAKE_URL = "postgres://city:" + "s3cretpw" + "@db:5432/city"
FAKE_KEY = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nabc\n-----END OPENSSH " + "PRIVATE KEY-----"


def load_status(root: Path):
    spec = importlib.util.spec_from_file_location("status_under_test", OPS / "status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ROOT, mod.APP, mod.STATUS, mod.KEY = root, root / "app", root / "status", root / "secrets" / "k"
    return mod


# ---- redaction ----

@pytest.mark.parametrize("secret", [FAKE_GH, FAKE_SK, FAKE_KEY, "someone@example.com"])
def test_redact_tokens(secret):
    out = secretscan.redact(f"before {secret} after")
    assert secret not in out and "[REDACTED]" in out


@pytest.mark.parametrize("line, kept", [
    ("password=hunter2hunter2", "password="),
    ("DB token: abcdef123456", "token: "),
    ("Authorization: Bearer abc.def.ghi123", "Authorization:"),
    ("Cookie: city_session=abc123; other=1", "Cookie:"),
    (FAKE_URL, "postgres://"),
])
def test_redact_key_values(line, kept):
    out = secretscan.redact(line)
    assert kept in out and "[REDACTED]" in out
    for word in ("hunter2", "abcdef123456", "abc.def", "abc123", "s3cretpw"):
        assert word not in out


def test_redact_keeps_ordinary_logs():
    line = "INFO: 127.0.0.1:5000 - GET /city/health HTTP/1.1 200 OK"
    assert secretscan.redact(line) == line


def test_find_tokens_and_forbidden_files():
    assert [k for k, _ in secretscan.find_tokens(f"x\n{FAKE_GH}\n")] == ["GitHub token"]
    assert secretscan.find_tokens("password = os.environ['X']  # no literal secret") == []
    for bad in [".env", "settings.toml", "secrets/db_password", "a/id_ed25519", "cert.pem"]:
        assert secretscan.forbidden_file(bad), bad
    for ok in ["settings.example.toml", "city/config.py", "ops/make-secrets.sh"]:
        assert not secretscan.forbidden_file(ok), ok


# ---- pre-push ----

def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    return repo


def _pre_push(repo):
    sha = _git(repo, "rev-parse", "HEAD")
    return subprocess.run([sys.executable, str(OPS / "pre-push"), "origin", "x"], cwd=repo, text=True,
                          input=f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n", capture_output=True)


@needs_git
def test_pre_push_allows_clean_commit(tmp_path):
    repo = _repo(tmp_path)
    (repo / "a.py").write_text("print('hello')\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "clean")
    assert _pre_push(repo).returncode == 0


@needs_git
@pytest.mark.parametrize("name, content", [("a.py", f"TOKEN = '{FAKE_GH}'\n"), ("settings.toml", "base_path='/city'\n"),
                                           (".env", "CITY_PORT=3032\n")])
def test_pre_push_blocks_secrets_and_instance_files(tmp_path, name, content):
    repo = _repo(tmp_path)
    (repo / name).write_text(content)
    _git(repo, "add", "-f", ".")
    _git(repo, "commit", "-qm", "oops")
    r = _pre_push(repo)
    assert r.returncode == 1 and name in r.stderr


# ---- status reporter ----

def test_parse_ps_both_formats(tmp_path):
    st = load_status(tmp_path)
    line = {"Service": "web", "State": "running", "Health": "healthy", "Status": "Up 2 minutes"}
    assert st.parse_ps(json.dumps(line))[0]["service"] == "web"
    assert st.parse_ps(json.dumps([line, {**line, "Service": "db"}]))[1]["service"] == "db"
    assert st.parse_ps("") == []


def test_overall_state(tmp_path):
    st = load_status(tmp_path)
    ok = {"docker_ok": True, "web_ok": True, "services": [{"state": "running", "health": "healthy"}]}
    assert st.overall_state("heartbeat", ok) == "running"
    assert st.overall_state("heartbeat", {**ok, "web_ok": False}) == "degraded"
    assert st.overall_state("heartbeat", {**ok, "services": [{"state": "exited", "health": ""}]}) == "degraded"
    assert st.overall_state("heartbeat", {**ok, "docker_ok": False}) == "down"
    assert st.overall_state("shutdown", ok) == "shutting down"
    assert st.overall_state("patch-pre", ok) == "updating"


def _fake_info(log_text):
    return {"at": datetime(2026, 12, 5, 4, 0, tzinfo=UTC), "version": "abc1234", "docker_ok": True,
            "docker_error": "", "web_ok": True, "web_health": '{"status": "ok"}',
            "services": [{"service": "web", "state": "running", "health": "healthy", "status": "Up"}],
            "logs": {"web": log_text}, "disk": "10% used", "memory": "5 of 9 GiB", "load": "0.1 0.1 0.1",
            "uptime_h": 1.0}


@needs_git
def test_report_reaches_remote_and_queues_when_offline(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    st = load_status(tmp_path)
    assert st.cmd_init(str(remote)) == 0          # real ssh-keygen, into tmp_path/secrets
    assert st.KEY.exists() and oct(st.KEY.stat().st_mode & 0o777) == "0o600"
    monkeypatch.setattr(st, "collect", lambda: _fake_info(f"login ok token={FAKE_GH}\nuser@example.com"))

    assert st.cmd_report("heartbeat", None, None, wait_push=0) == 0
    files = _git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert "STATUS.md" in files and "reports/2026/12/05-0400-heartbeat.md" in files
    report = _git(remote, "show", "main:reports/2026/12/05-0400-heartbeat.md")
    assert FAKE_GH not in report and "user@example.com" not in report and "[REDACTED]" in report
    status_md = _git(remote, "show", "main:STATUS.md")
    assert "**State:** running" in status_md and "Last heartbeat:** 2026-12-05 04:00 UTC" in status_md

    # GitHub unreachable: the report queues locally, then goes out with the next push.
    _git(st.STATUS, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    assert st.cmd_report("incident", "web down", None, wait_push=0) == 0
    assert st.queued() >= 1
    assert st.cmd_report("patch-pre", "rollout", "previous images", wait_push=1) == 3
    _git(st.STATUS, "remote", "set-url", "origin", str(remote))
    assert st.push() is True
    files = _git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert any(f.endswith("-incident.md") for f in files) and any(f.endswith("-patch-pre.md") for f in files)


def test_uninitialized_never_fails_systemd(tmp_path, capsys):
    st = load_status(tmp_path)
    for cmd in (["heartbeat"], ["shutdown"], ["boot", "--wait", "0"]):
        assert st.main(cmd) == 0
    assert st.main(["test"]) == 1


# ---- requests from the security service (phase 7) ----

@needs_git
def test_serve_answers_the_security_services_requests(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    st = load_status(tmp_path)
    assert st.cmd_init(str(remote)) == 0
    monkeypatch.setattr(st, "collect", lambda: _fake_info("all quiet"))
    monkeypatch.setattr(st, "vm_snapshot", lambda: "VM snapshot taken")
    req = st.STATUS / "requests"
    assert req.stat().st_mode & 0o7777 == 0o2775             # init made it, writable by the city group
    (req / "20261207-013000-patch-pre-abc123.json").write_text(json.dumps(
        {"kind": "patch-pre", "message": f"Replacing web, token={FAKE_GH}", "rollback": "previous images"}))
    (req / "20261207-013001-vm-snapshot-def456.json").write_text(json.dumps({"kind": "vm-snapshot"}))
    (req / "20261207-013002-evil-aaaaaa.json").write_text(json.dumps({"kind": "../../etc"}))
    (req / "20261207-013003-bad-bbbbbb.json").write_text("not json")
    assert st.main(["serve"]) == 0
    assert not list(req.glob("*.json"))
    pre = json.loads((req / "20261207-013000-patch-pre-abc123.result").read_text())
    assert pre["pushed"] is True and pre["report"].endswith("-patch-pre.md") and pre["state"] == "updating"
    assert json.loads((req / "20261207-013001-vm-snapshot-def456.result").read_text()) == \
        {"pushed": True, "report": "VM snapshot taken"}
    assert "unknown request kind" in json.loads((req / "20261207-013002-evil-aaaaaa.result").read_text())["error"]
    assert "error" in json.loads((req / "20261207-013003-bad-bbbbbb.result").read_text())
    files = _git(remote, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert not any(f.startswith("requests/") for f in files)             # never committed
    report = _git(remote, "show", f"main:{pre['report']}")
    assert "Replacing web" in report and FAKE_GH not in report and "previous images" in report


def test_vm_snapshot_copies_what_trivy_needs(tmp_path):
    st = load_status(tmp_path)
    assert "skipped" in st.vm_snapshot()                     # no /srv/city/security folder
    if not Path("/var/lib/dpkg/status").is_file():
        pytest.skip("not a Debian host")
    (tmp_path / "security").mkdir()
    assert st.vm_snapshot().startswith("VM snapshot taken")
    root = tmp_path / "security" / "vm" / "root"
    assert (root / "var/lib/dpkg/status").read_bytes() == Path("/var/lib/dpkg/status").read_bytes()
    assert "ID=" in (root / "etc/os-release").read_text()
    info = json.loads((tmp_path / "security" / "vm" / "info.json").read_text())
    assert set(info) >= {"at", "kernel", "reboot_required", "reboot_packages", "unattended_upgrades", "uptime_h"}
