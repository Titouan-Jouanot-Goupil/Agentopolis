#!/usr/bin/env python3
"""Status reporter: pushes the city's state to its own private GitHub repo.

Standard library and git only, run as the city user on the VM, outside
Docker, so it still reports when Docker or the database is broken.

  ops/status.py init <git-url>      deploy key + local clone in /srv/city/status
  ops/status.py test                push a first report
  ops/status.py heartbeat           every 6 hours (systemd timer)
  ops/status.py boot [--wait 180]   at VM start (systemd), once the city answers
  ops/status.py shutdown            before the VM stops (systemd)
  ops/status.py report <kind> [-m MESSAGE] [--rollback PLAN] [--wait-push SECONDS]
  ops/status.py push                send queued reports
  ops/status.py show                local state and queue
  ops/status.py serve               answer the security service's requests (a user path unit runs it)
  ops/status.py vm-snapshot         copy the VM's package list for the security service's scan
  ops/status.py install-user-units  install and start that path unit and the full-stop wake timer
                                    (ops/wake.py), as the city user, no root

Reports queue as local commits when GitHub cannot be reached, and go out with
the next push. --wait-push makes the command exit 3 if the report could not be
pushed in time, so a risky action can be postponed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from secretscan import redact  # noqa: E402

ROOT = Path(os.environ.get("CITY_ROOT", "/srv/city"))
APP = ROOT / "app"
STATUS = ROOT / "status"
KEY = ROOT / "secrets" / "status_deploy_key"
LOG_LINES = 100
LOG_BYTES_PER_SERVICE = 8_000
REPORT_MAX_BYTES = 200_000
REPORTS_KEEP_DAYS = 90
BRANCH = "main"

DEFAULT_MESSAGES = {
    "boot": "The VM has started and the city is coming back.",
    "shutdown": "The VM is shutting down or rebooting.",
    "heartbeat": "Routine heartbeat.",
    "test": "Test report from ops/status.py test.",
}


class StatusError(Exception):
    pass


# ---------- helpers ----------

def run(cmd: list[str], *, cwd: Path | None = None, timeout: int = 30, env: dict | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, f"{' '.join(cmd[:3])}: timed out after {timeout}s"
    return p.returncode, (p.stdout + p.stderr).strip()


def git_env() -> dict:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if KEY.exists():
        env["GIT_SSH_COMMAND"] = (
            f"ssh -i {KEY} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"
            " -o BatchMode=yes -o ConnectTimeout=15"
        )
    return env


def git(*args: str, timeout: int = 60) -> tuple[int, str]:
    return run(["git", *args], cwd=STATUS, timeout=timeout, env=git_env())


def docker_env() -> dict:
    """Always the city user's rootless daemon, never the root one."""
    env = dict(os.environ)
    if not env.get("DOCKER_HOST"):
        runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        env["DOCKER_HOST"] = f"unix://{runtime}/docker.sock"
    return env


def compose(*args: str, timeout: int = 30) -> tuple[int, str]:
    return run(["docker", "compose", "-f", str(APP / "compose.yaml"), *args], cwd=APP, timeout=timeout,
               env=docker_env())


def now_utc() -> datetime:
    return datetime.now(UTC)


def truncate_log(text: str, limit: int = LOG_BYTES_PER_SERVICE) -> str:
    """Keep the last `limit` UTF-8 bytes, starting at a line boundary."""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    marker = b"[... truncated]\n"
    if limit <= len(marker):
        return marker[:limit].decode("ascii")
    tail = encoded[-max(0, limit - len(marker)):]
    if b"\n" in tail:
        tail = tail[tail.index(b"\n") + 1:]
    else:
        tail = b""
    return (marker + tail).decode("utf-8", errors="ignore")


# ---------- collecting ----------

def web_health_url() -> str:
    base, port = "/city", "3032"
    settings = ROOT / "settings.toml"
    try:
        with settings.open("rb") as f:
            base = "/" + str(tomllib.load(f).get("base_path", base)).strip("/")
    except (OSError, tomllib.TOMLDecodeError):
        pass
    try:
        for line in (APP / ".env").read_text().splitlines():
            if line.strip().startswith("CITY_PORT="):
                port = line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return f"http://127.0.0.1:{port}{base}/health"


def web_health() -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(web_health_url(), timeout=5) as resp:
            body = json.loads(resp.read().decode() or "{}")
            return body.get("status") == "ok", json.dumps(body)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def parse_ps(output: str) -> list[dict]:
    """docker compose ps --format json prints a JSON array or one object per line."""
    output = output.strip()
    if not output:
        return []
    if output.startswith("["):
        rows = json.loads(output)
    else:
        rows = [json.loads(line) for line in output.splitlines() if line.strip().startswith("{")]
    return [
        {"service": r.get("Service", "?"), "state": r.get("State", "?"), "health": r.get("Health", ""),
         "status": r.get("Status", "")}
        for r in rows
    ]


def collect() -> dict:
    info: dict = {"at": now_utc()}
    code, out = run(["git", "-C", str(APP), "rev-parse", "--short", "HEAD"])
    info["version"] = out if code == 0 else "unknown"

    code, out = compose("ps", "--all", "--format", "json")
    info["docker_ok"] = code == 0
    info["services"] = []
    info["docker_error"] = "" if code == 0 else out[-500:]
    if code == 0:
        try:
            info["services"] = parse_ps(out)
        except json.JSONDecodeError:
            info["docker_error"] = "could not parse docker compose ps"

    info["web_ok"], info["web_health"] = web_health()

    logs: dict[str, str] = {}
    if info["docker_ok"]:
        for svc in sorted({s["service"] for s in info["services"]}):
            _, out = compose("logs", "--no-color", "--tail", str(LOG_LINES), svc, timeout=30)
            logs[svc] = truncate_log(out)
    else:
        _, out = run(["journalctl", "--user", "-u", "docker", "-n", str(LOG_LINES), "--no-pager"])
        logs["docker (journal)"] = truncate_log(out)
    info["logs"] = logs

    try:
        du = shutil.disk_usage(ROOT)
        info["disk"] = f"{du.used / du.total:.0%} used, {du.free / 2**30:.1f} GiB free"
    except OSError:
        info["disk"] = "unknown"
    info["memory"] = meminfo()
    try:
        info["load"] = " ".join(Path("/proc/loadavg").read_text().split()[:3])
        info["uptime_h"] = float(Path("/proc/uptime").read_text().split()[0]) / 3600
    except OSError:
        info["load"], info["uptime_h"] = "unknown", 0.0
    return info


def meminfo() -> str:
    try:
        fields = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        total = int(fields["MemTotal"].split()[0]) / 2**20
        avail = int(fields["MemAvailable"].split()[0]) / 2**20
        return f"{avail:.1f} of {total:.1f} GiB available"
    except (OSError, KeyError, ValueError):
        return "unknown"


def overall_state(kind: str, info: dict) -> str:
    if kind == "shutdown":
        return "shutting down"
    if kind.endswith("-pre"):
        return "updating"
    if not info["docker_ok"]:
        return "down"
    bad = [s for s in info["services"] if s["state"] != "running" or s["health"] not in ("", "healthy")]
    if bad or not info["services"] or not info["web_ok"]:
        return "degraded"
    return "running"


# ---------- writing ----------

def service_table(info: dict) -> str:
    if not info["docker_ok"]:
        return f"Docker is unreachable: `{info['docker_error'] or 'no answer'}`\n"
    if not info["services"]:
        return "No city containers found.\n"
    rows = ["| Service | State | Health | Status |", "| --- | --- | --- | --- |"]
    for s in info["services"]:
        rows.append(f"| {s['service']} | {s['state']} | {s['health'] or '-'} | {s['status']} |")
    return "\n".join(rows) + "\n"


def render_report(kind: str, state: str, message: str, rollback: str | None, info: dict) -> str:
    at = info["at"].strftime("%Y-%m-%d %H:%M:%S UTC")
    parts = [
        f"# {kind} report, {at}\n",
        f"- **State:** {state}",
        f"- **What is happening:** {message}",
        f"- **City version:** `{info['version']}`",
    ]
    if rollback:
        parts.append(f"- **Rollback plan:** {rollback}")
    parts += [
        "\n## Services\n", service_table(info),
        "## Website health\n", f"{'OK' if info['web_ok'] else 'FAILING'}: `{info['web_health']}`\n",
        "## Host\n",
        f"- Disk under /srv/city: {info['disk']}",
        f"- Memory: {info['memory']}",
        f"- Load: {info['load']}",
        f"- Uptime: {info['uptime_h']:.1f} h\n",
        f"## Last {LOG_LINES} log lines per service (redacted)\n",
    ]
    prefix = redact("\n".join(parts))
    logs = [(svc, truncate_log(text)) for svc, text in info["logs"].items()]

    def assemble(entries: list[tuple[str, str]]) -> str:
        section = "".join(f"### {svc}\n\n~~~~\n{text.replace('~~~~', '~~~')}\n~~~~\n" for svc, text in entries)
        return redact(prefix + section)

    report = assemble(logs)
    if len(report.encode("utf-8")) <= REPORT_MAX_BYTES:
        return report
    # Reduce the log section until the rendered document fits, sharing the
    # available space across services and preserving each retained tail.
    low, high = 0, LOG_BYTES_PER_SERVICE
    while low < high:
        middle = (low + high + 1) // 2
        candidate = assemble([(svc, truncate_log(text, middle)) for svc, text in logs])
        if len(candidate.encode("utf-8")) <= REPORT_MAX_BYTES:
            low = middle
        else:
            high = middle - 1
    report = assemble([(svc, truncate_log(text, low)) for svc, text in logs])
    if len(report.encode("utf-8")) <= REPORT_MAX_BYTES:
        return report
    # Metadata alone can exceed the cap; retain a valid UTF-8 prefix as a last resort.
    return report.encode("utf-8")[:REPORT_MAX_BYTES].decode("utf-8", errors="ignore")


def render_status(kind: str, state: str, message: str, rollback: str | None, info: dict, recent: list[str]) -> str:
    at = info["at"].strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# City status\n",
        f"- **State:** {state}",
        f"- **Last heartbeat:** {at}. Older than 7 hours means the city or the VM is down.",
        f"- **Now:** {message} ({kind})",
        f"- **Rollback plan:** {rollback or 'none needed'}",
        "- **Open Critical and High CVEs:** on the website's Security page (scanned every night)",
        f"- **City version:** `{info['version']}`\n",
        "## Services\n", service_table(info),
        "## Last reports\n",
    ]
    lines += [f"- [{p}]({p})" for p in recent] or ["- none yet"]
    return redact("\n".join(lines) + "\n")


def report_path(kind: str, at: datetime) -> Path:
    rel = Path("reports") / at.strftime("%Y") / at.strftime("%m") / f"{at:%d-%H%M}-{kind}.md"
    if (STATUS / rel).exists():
        rel = rel.with_name(f"{at:%d-%H%M%S}-{kind}.md")
    return rel


def recent_reports(limit: int = 10) -> list[str]:
    reports = STATUS / "reports"
    if not reports.is_dir():
        return []
    files = sorted((p.relative_to(STATUS).as_posix() for p in reports.rglob("*.md")), reverse=True)
    return files[:limit]


def prune_reports(now: datetime) -> None:
    """Delete dated report files older than the retention window."""
    reports = STATUS / "reports"
    if not reports.is_dir():
        return
    cutoff = now.date() - timedelta(days=REPORTS_KEEP_DAYS)
    for path in reports.rglob("*"):
        if not path.is_file() or path.suffix != ".md":
            continue
        try:
            year, month = int(path.parent.parent.name), int(path.parent.name)
            day = int(path.name[:2])
            report_date = datetime(year, month, day).date()
        except (ValueError, IndexError):
            continue
        if report_date < cutoff:
            path.unlink()
    for path in sorted((p for p in reports.rglob("*") if p.is_dir()), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass


def require_repo() -> None:
    if not (STATUS / ".git").is_dir():
        raise StatusError(f"status repo not initialized: run ops/status.py init <git-url> ({STATUS} missing)")


def write_report(kind: str, message: str | None, rollback: str | None) -> tuple[Path, str]:
    require_repo()
    if not kind.replace("-", "").isalnum() or len(kind) > 40:
        raise StatusError(f"invalid report kind: {kind!r}")
    info = collect()
    state = overall_state(kind, info)
    message = message or DEFAULT_MESSAGES.get(kind, kind)
    rel = report_path(kind, info["at"])
    (STATUS / rel).parent.mkdir(parents=True, exist_ok=True)
    (STATUS / rel).write_text(render_report(kind, state, message, rollback, info))
    prune_reports(info["at"])
    (STATUS / "STATUS.md").write_text(render_status(kind, state, message, rollback, info, recent_reports()))
    git("add", "-A", "--", "STATUS.md", "reports")
    code, out = git("commit", "-q", "-m", f"{kind}: {state}")
    if code != 0 and "nothing to commit" not in out:
        raise StatusError(f"git commit failed: {out}")
    return rel, state


# ---------- pushing ----------

def has_remote() -> bool:
    code, out = git("remote")
    return code == 0 and "origin" in out.split()


def queued() -> int:
    code, _ = git("rev-parse", "--verify", "-q", f"origin/{BRANCH}")
    rng = f"origin/{BRANCH}..HEAD" if code == 0 else "HEAD"
    code, out = git("rev-list", "--count", rng)
    return int(out) if code == 0 and out.isdigit() else 0


def github_blocked() -> float:
    """Seconds left of the tester's "GitHub blocked" drill, or 0."""
    try:
        until = float(block_file().read_text().strip() or 0)
    except (OSError, ValueError):
        return 0.0
    left = until - time.time()
    if left <= 0:
        block_file().unlink(missing_ok=True)
        return 0.0
    return left


def push_once() -> tuple[bool, str]:
    if not has_remote():
        return False, "no remote configured"
    if github_blocked():
        # The drill: the push really goes out, to an address that refuses it, so
        # the report queues as a local commit exactly as when GitHub is down.
        code, out = git("-c", f"remote.origin.pushurl={BLOCKED_URL}", "push", "-q", "origin", f"HEAD:{BRANCH}")
        return False, "GitHub blocked by a crash drill: " + (out.strip().splitlines() or ["push refused"])[-1]
    code, out = git("push", "-q", "origin", f"HEAD:{BRANCH}")
    if code == 0:
        return True, ""
    # The remote moved (for example a README edit on GitHub): rebase and retry once.
    pcode, pout = git("pull", "-q", "--rebase", "origin", BRANCH)
    if pcode != 0:
        git("rebase", "--abort")
        return False, out or pout
    code, out = git("push", "-q", "origin", f"HEAD:{BRANCH}")
    return code == 0, out


def push(wait: int = 0) -> bool:
    deadline = time.monotonic() + wait
    delay = 5
    while True:
        ok, err = push_once()
        if ok:
            return True
        if time.monotonic() + delay > deadline:
            print(f"push failed, {queued()} report(s) queued in {STATUS}: {err.splitlines()[-1] if err else ''}",
                  file=sys.stderr)
            return False
        time.sleep(delay)
        delay = min(delay * 2, 30)


# ---------- requests from the security service ----------
# The security container never sees the deploy key: it drops a request file in
# /srv/city/status/requests/, and a path unit of the city user runs `serve`.

REQUEST_KINDS = ("patch-pre", "patch-post", "incident", "rollback", "vm-snapshot", "finding", "drill",
                 "drill-github")
BLOCKED_URL = "ssh://git@127.0.0.1:9/github-blocked-by-a-drill.git"
MAX_BLOCK_S = 1800


def block_file() -> Path:
    return STATUS / ".git" / "city-drill-block"        # inside .git: never committed


def block_github(seconds: float) -> str:
    """The tester's drill: pushes fail for `seconds` (0 lifts the block)."""
    seconds = max(0.0, min(float(seconds), MAX_BLOCK_S))
    if seconds == 0:
        block_file().unlink(missing_ok=True)
        return "GitHub unblocked"
    block_file().write_text(f"{time.time() + seconds:.0f}\n")
    return f"GitHub blocked for {seconds:.0f} s"


def exclude_requests() -> None:
    """The requests folder lives in the status clone but is never committed."""
    exclude = STATUS / ".git" / "info" / "exclude"
    try:
        text = exclude.read_text() if exclude.exists() else ""
        if "/requests/" not in text.split():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text(text + ("" if text.endswith("\n") or not text else "\n") + "/requests/\n")
    except OSError:
        pass


def cmd_serve() -> int:
    """Answer every waiting request: write the report and push it (or take the VM
    snapshot), then leave <name>.result for the security service."""
    import fcntl

    requests = STATUS / "requests"
    if not requests.is_dir():
        return 0
    with open(requests / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (STATUS / ".git").is_dir():
            exclude_requests()
        for req in sorted(requests.glob("*.json")):
            result: dict = {"pushed": False}
            try:
                if req.is_symlink() or not req.is_file() or req.stat().st_size > 64_000:
                    raise StatusError("not a regular request file")
                data = json.loads(req.read_text())
                kind = str(data.get("kind") or "")
                if kind not in REQUEST_KINDS:
                    raise StatusError(f"unknown request kind {kind!r}")
                if kind == "vm-snapshot":
                    result = {"pushed": True, "report": vm_snapshot()}
                elif kind == "drill-github":
                    require_repo()
                    result = {"pushed": True, "report": block_github(float(data.get("seconds") or 0))}
                else:
                    message = redact(str(data.get("message") or ""))[:4000]
                    rollback = redact(str(data.get("rollback") or ""))[:1000] or None
                    rel, state = write_report(kind, message, rollback)
                    pushed = push(0 if github_blocked() else 60)
                    result = {"report": str(rel), "state": state, "pushed": pushed, "queued": queued()}
            except (StatusError, ValueError, OSError) as exc:
                result["error"] = str(exc)[:500]
            out = req.with_suffix(".result")
            out.write_text(json.dumps(result))
            out.chmod(0o664)
            req.unlink(missing_ok=True)
        # results nobody read (the security service gave up waiting) go after a day
        for old in requests.glob("*.result"):
            if time.time() - old.stat().st_mtime > 86400:
                old.unlink(missing_ok=True)
    return 0


def vm_snapshot() -> str:
    """Copy what Trivy needs to scan the VM's Debian packages into
    /srv/city/security/vm/root (os-release, dpkg status), with a few facts the
    Security page shows (pending reboot, unattended upgrades)."""
    security = ROOT / "security"
    if not security.is_dir():
        return f"no {security} folder: skipped"
    root = security / "vm" / "root"
    for rel in ("etc/os-release", "etc/debian_version", "var/lib/dpkg/status"):   # Trivy's Debian analyzers
        src = Path("/") / rel
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(src.read_bytes())          # os-release is a symlink: copy its content
        tmp.chmod(0o664)
        tmp.replace(dst)
    reboot = Path("/run/reboot-required")
    reboot_time = ""
    try:
        for line in Path("/etc/apt/apt.conf.d/52agentopolis-unattended").read_text().splitlines():
            if "Automatic-Reboot-Time" in line:
                reboot_time = line.split('"')[1]
    except (OSError, IndexError):
        pass
    code, active = run(["systemctl", "is-active", "unattended-upgrades"])
    code2, kernel = run(["uname", "-r"])
    info = {
        "at": now_utc().isoformat(timespec="seconds"),
        "kernel": kernel if code2 == 0 else "",
        "reboot_required": reboot.exists(),
        "reboot_packages": (Path("/run/reboot-required.pkgs").read_text().split()
                            if Path("/run/reboot-required.pkgs").exists() else []),
        "reboot_time": reboot_time,
        "unattended_upgrades": active.strip() or "unknown",
        "uptime_h": round(float(Path("/proc/uptime").read_text().split()[0]) / 3600, 1),
    }
    out = security / "vm" / "info.json"
    tmp = out.with_name("info.json.tmp")
    tmp.write_text(json.dumps(info))
    tmp.chmod(0o664)
    tmp.replace(out)
    return f"VM snapshot taken ({info['kernel']}, reboot required: {info['reboot_required']})"


USER_UNITS = ("city-status-requests.path", "city-status-requests.service", "city-wake.timer", "city-wake.service")
# Started (and enabled) by install-user-units; the services are started by them.
STARTED_UNITS = ("city-status-requests.path", "city-wake.timer")


def requests_dir() -> Path:
    """The folder the security service (user 10001, group 0 inside = the city
    group) writes its report requests to: group-writable whatever the umask."""
    path = STATUS / "requests"
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o2775)
    return path


def cmd_install_user_units() -> int:
    """Install the path unit that runs `serve` (systemd user units of the city user:
    no root needed; lingering keeps them running without a login)."""
    target = Path(os.environ.get("HOME", str(ROOT / "home"))) / ".config" / "systemd" / "user"
    target.mkdir(parents=True, exist_ok=True)
    for unit in USER_UNITS:
        (target / unit).write_text((APP / "ops" / "systemd" / "user" / unit).read_text())
    for cmd in (["daemon-reload"], ["enable", "--now", *STARTED_UNITS]):
        code, out = run(["systemctl", "--user", *cmd])
        if code != 0:
            raise StatusError(f"systemctl --user {' '.join(cmd)} failed: {out}")
    requests_dir()
    wake = ROOT / "wake"                 # full stop: written by the security service, read by ops/wake.py
    wake.mkdir(parents=True, exist_ok=True)
    wake.chmod(0o2775)
    print(f"installed {', '.join(USER_UNITS)} in {target} and started {', '.join(STARTED_UNITS)}")
    return 0


# ---------- commands ----------

def cmd_init(url: str) -> int:
    KEY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not KEY.exists():
        code, out = run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "city-status", "-f", str(KEY)])
        if code != 0:
            raise StatusError(f"ssh-keygen failed: {out}")
    KEY.chmod(0o600)
    if not (STATUS / ".git").is_dir():
        STATUS.mkdir(parents=True, exist_ok=True)
        code, _ = run(["git", "clone", "-q", url, str(STATUS)], timeout=60, env=git_env())
        if code != 0:  # key not added yet, or empty repo: start locally, push later
            run(["git", "init", "-q", "-b", BRANCH, str(STATUS)])
            git("remote", "add", "origin", url)
    else:
        git("remote", "set-url", "origin", url)
    git("config", "user.name", "City status reporter")
    git("config", "user.email", "status@localhost")
    git("config", "core.hooksPath", "/dev/null")
    exclude_requests()
    requests_dir()
    print("Deploy key (add it to the private status repo: Settings, Deploy keys, Allow write access):\n")
    print(Path(str(KEY) + ".pub").read_text().strip())
    print("\nThen run: ops/status.py test")
    return 0


def cmd_report(kind: str, message: str | None, rollback: str | None, wait_push: int,
               fail_if_queued: bool = True) -> int:
    rel, state = write_report(kind, message, rollback)
    print(f"report {rel} ({state})")
    if push(wait_push):
        print("pushed")
        return 0
    return 3 if (wait_push and fail_if_queued) else 0


def wait_for_city(seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if web_health()[0]:
            return
        time.sleep(5)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("url")
    sub.add_parser("test")
    sub.add_parser("heartbeat")
    b = sub.add_parser("boot")
    b.add_argument("--wait", type=int, default=180, help="seconds to wait for the website first")
    sub.add_parser("shutdown")
    r = sub.add_parser("report")
    r.add_argument("kind")
    r.add_argument("-m", "--message")
    r.add_argument("--rollback")
    r.add_argument("--wait-push", type=int, default=0)
    sub.add_parser("push")
    sub.add_parser("show")
    sub.add_parser("serve")
    sub.add_parser("vm-snapshot")
    sub.add_parser("install-user-units")
    a = p.parse_args(argv)

    try:
        if a.cmd == "init":
            return cmd_init(a.url)
        if a.cmd == "test":
            return cmd_report("test", None, None, wait_push=60)
        if a.cmd in ("heartbeat", "boot", "shutdown") and not (STATUS / ".git").is_dir():
            # Not set up yet: say so, but never fail a systemd unit for it.
            print(f"status repo not initialized ({STATUS}); skipping {a.cmd} report", file=sys.stderr)
            return 0
        if a.cmd == "serve":
            return cmd_serve()
        if a.cmd == "vm-snapshot":
            print(vm_snapshot())
            return 0
        if a.cmd == "install-user-units":
            return cmd_install_user_units()
        if a.cmd in ("heartbeat", "boot"):
            try:
                vm_snapshot()        # the security service's scan reads it; never fail the report for it
            except OSError as exc:
                print(f"vm snapshot failed: {exc}", file=sys.stderr)
        if a.cmd == "heartbeat":
            return cmd_report("heartbeat", None, None, wait_push=0)
        if a.cmd == "boot":
            wait_for_city(a.wait)
            return cmd_report("boot", None, None, wait_push=120, fail_if_queued=False)
        if a.cmd == "shutdown":
            return cmd_report("shutdown", None, None, wait_push=30, fail_if_queued=False)
        if a.cmd == "report":
            return cmd_report(a.kind, a.message, a.rollback, a.wait_push)
        if a.cmd == "push":
            require_repo()
            return 0 if push() else 3
        if a.cmd == "show":
            require_repo()
            print(f"repo: {STATUS}\nqueued reports: {queued()}\nhealth url: {web_health_url()}")
            print(f"last reports: {', '.join(recent_reports(3)) or 'none'}")
            return 0
    except StatusError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
