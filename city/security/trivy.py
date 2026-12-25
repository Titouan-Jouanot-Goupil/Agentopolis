"""Trivy, pinned in the security image: scans of the city's images and of the
VM's package list, turned into rows for the vulns table.

Trivy reads images through the rootless Docker socket and keeps its database
in the trivy-cache volume. The database is downloaded once per scan run;
every scan after that skips the update.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path

TRIVY = os.environ.get("CITY_TRIVY", "trivy")
CACHE = os.environ.get("CITY_TRIVY_CACHE", "/cache/trivy")
LEFTOVER = 6 * 3600             # seconds: no scan lasts that long
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
# Findings in a binary the city pins (Codex, Claude Code, Ollama, Trivy...) are
# fixed by bumping the pin in the repo: an admin's decision (notify only).
PINNED_KINDS = {"gobinary", "rustbinary", "node-pkg", "jar", "bun"}
# Python packages a rebuild cannot move either: aider-chat pins every dependency
# to an exact version (a new Aider release brings new ones), and pip's own
# bundled libraries (listed in its vendor.txt, so Trivy gives them no path)
# change only with pip.
PINNED_PY_PATHS = {"opt/aider/": "aider pin"}
PIP_BUNDLED = "python-pkg (bundled in pip)"


class TrivyError(Exception):
    pass


def scratch(now: float | None = None) -> str:
    """Trivy's temporary folder, on the cache volume: it writes an image's layers there, gigabytes for the
    scanner images, and /tmp is memory (the scan was killed for it). What a killed scan left is removed."""
    folder = Path(CACHE) / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if (now or time.time()) - old.lstat().st_mtime > LEFTOVER:
            if old.is_dir() and not old.is_symlink():
                shutil.rmtree(old, ignore_errors=True)
            else:
                old.unlink(missing_ok=True)
    return str(folder)


async def _run(args: list[str], timeout: float) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        TRIVY, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "TRIVY_CACHE_DIR": CACHE, "TMPDIR": scratch(), "TRIVY_NO_PROGRESS": "true",
             "DOCKER_HOST": os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")})
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise TrivyError(f"trivy {args[0]} timed out after {timeout:.0f} s") from None
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def update_db(timeout: float = 900) -> None:
    code, _, err = await _run(["image", "--download-db-only", "--quiet"], timeout)
    if code != 0:
        raise TrivyError("trivy could not download its database: " + err.strip()[-400:])


async def version() -> str:
    code, out, err = await _run(["--version"], 30)
    return (out or err).strip().splitlines()[0] if (out or err).strip() else f"exit {code}"


COMMON = ["--format", "json", "--scanners", "vuln", "--quiet", "--skip-db-update", "--skip-java-db-update",
          "--list-all-pkgs", "--timeout", "20m"]


async def scan_image(ref: str, timeout: float = 1500) -> dict:
    code, out, err = await _run(["image", *COMMON, "--image-src", "docker", ref], timeout)
    return _report(code, out, err, ref)


async def save_sbom(ref: str, path: Path, timeout: float = 1500) -> None:
    """The image's list of packages (CycloneDX), to look for new findings later without the image."""
    code, out, err = await _run(["image", "--quiet", "--format", "cyclonedx", "--image-src", "docker", ref], timeout)
    if code != 0:
        raise TrivyError(f"trivy failed on {ref}: " + err.strip()[-500:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out)


async def scan_sbom(path: Path, timeout: float = 600) -> dict:
    code, out, err = await _run(["sbom", *COMMON, str(path)], timeout)
    return _report(code, out, err, path.name)


async def scan_rootfs(path: str, timeout: float = 900) -> dict:
    code, out, err = await _run(["rootfs", *COMMON, path], timeout)
    return _report(code, out, err, path)


def _report(code: int, out: str, err: str, what: str) -> dict:
    if code != 0:
        raise TrivyError(f"trivy failed on {what}: " + err.strip()[-500:])
    try:
        return json.loads(out)
    except ValueError:
        raise TrivyError(f"trivy printed no JSON for {what}: " + (out or err).strip()[-300:]) from None


def findings(report: dict) -> list[dict]:
    """One row per (package, installed version, CVE), with the status it gets:
    open (a rebuild can fix it), needs_approval (pinned: a binary, Aider's
    dependencies, pip's bundled libraries)."""
    rows: dict[tuple, dict] = {}
    for result in report.get("Results") or []:
        kind = str(result.get("Type") or "")
        for v in result.get("Vulnerabilities") or []:
            severity = str(v.get("Severity") or "UNKNOWN").upper()
            row = {
                "package": str(v.get("PkgName") or "?"),
                "installed": str(v.get("InstalledVersion") or ""),
                "fixed_in": str(v.get("FixedVersion") or ""),
                "cve": str(v.get("VulnerabilityID") or "?"),
                "severity": severity if severity in SEVERITIES else "UNKNOWN",
                "title": str(v.get("Title") or "")[:300],
            }
            row["kind"], row["status"] = _kind_status(kind, str(v.get("PkgPath") or ""))
            rows[(row["package"], row["installed"], row["cve"])] = row
    return list(rows.values())


def _kind_status(kind: str, path: str) -> tuple[str, str]:
    if kind in PINNED_KINDS:
        return kind, "needs_approval"
    if kind == "python-pkg":
        if not path:
            return PIP_BUNDLED, "needs_approval"
        for prefix, label in PINNED_PY_PATHS.items():
            if path.startswith(prefix):
                return f"{kind} ({label})", "needs_approval"
    return kind, "open"


def packages(report: dict) -> set[tuple[str, str, str]]:
    """Every package Trivy listed: (type, name, version). Two builds with the same
    set are the same as far as patching goes."""
    out = set()
    for result in report.get("Results") or []:
        for p in result.get("Packages") or []:
            out.add((str(result.get("Type") or ""), str(p.get("Name") or ""), str(p.get("Version") or "")))
    return out


def counts(rows: list[dict]) -> dict[str, int]:
    out = {s: 0 for s in SEVERITIES}
    for r in rows:
        out[r["severity"]] = out.get(r["severity"], 0) + 1
    return out


def serious(rows: list[dict], *, rebuildable: bool = False) -> int:
    """Critical and High findings; with rebuildable, only those in packages a
    rebuild controls (not a pinned tool, not a library bundled in pip)."""
    return sum(1 for r in rows if r["severity"] in ("CRITICAL", "HIGH") and (not rebuildable or r["status"] == "open"))


def fixable(rows: list[dict]) -> list[dict]:
    """Findings a rebuild can fix: a fixed version exists and no pin holds it back."""
    return [r for r in rows if r["fixed_in"] and r["status"] == "open"]
