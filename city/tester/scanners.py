"""The scanners, each in a short-lived hardened container started by the tester:
testssl.sh (TLS settings of the public site), ZAP (a baseline scan of the live
site; a full scan of the throwaway copy) and Nuclei (the throwaway copy only).

Their images (city-scanner-*) are built from images/scanners/ like every other
city image, so the security service scans and rebuilds them too.
"""

from __future__ import annotations

import json
import re
import secrets
import shlex
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from city.security.compose import Compose, APP, run as run_cmd
from city.tester.run import TestRun

TESTSSL = "city-scanner-testssl:latest"
ZAP = "city-scanner-zap:latest"
NUCLEI = "city-scanner-nuclei:latest"
LAYOUT = "city-scanner-layout:latest"       # a headless browser (city/tester/layout.py)
SCANNERS = {TESTSSL: "scanner-testssl", ZAP: "scanner-zap", NUCLEI: "scanner-nuclei", LAYOUT: "scanner-layout"}
DOCKERFILES = Path(APP) / "images" / "scanners"
UA = "agentopolis-tester"
TESTSSL_SEVERITY = {"CRITICAL": "critical", "HIGH": "high", "MEDIUM": "medium", "LOW": "low"}
ZAP_RISK = {"3": "high", "2": "medium", "1": "low", "0": "info"}
NUCLEI_SEVERITY = {"critical": "critical", "high": "high", "medium": "medium", "low": "low", "info": "info"}
# ZAP's baseline on the live site: crawl and look, never post a form (the login
# form would count failed sign-ins), marked by its user agent.
ZAP_PASSIVE_OPTIONS = ("-config spider.postform=false -config spider.processform=false"
                       f" -config connection.defaultUserAgent={UA}/zap-baseline")


@asynccontextmanager
async def scanner_image(image: str):
    """Make one scanner image available for its scan, then free its layers."""
    code, _ = await run_cmd(["docker", "image", "inspect", image], timeout=30, keep=None)
    if code != 0:
        service = SCANNERS[image]
        code, out = await Compose(Path(APP)).__call__("--profile", "scanners", "build", service,
                                                     timeout=3600)
        if code != 0:
            raise RuntimeError(f"could not build {image}: {out[-500:]}")
    try:
        yield
    finally:
        # Best effort: a failed removal must never hide the scan's result or error. The
        # upstream image goes too (ZAP: 3.5 GB); the next weekly scan pulls it again.
        for name in [image, *upstream(image)]:
            await run_cmd(["docker", "image", "rm", name], timeout=120, keep=None)


def upstream(image: str) -> list[str]:
    """The images a scanner is built FROM, but never an official base image (no "/" in its
    name, python:3.13-slim for example): the city's own images share those."""
    try:
        text = (DOCKERFILES / SCANNERS[image].removeprefix("scanner-") / "Dockerfile").read_text()
    except OSError:
        return []
    args = dict(re.findall(r"^ARG (\w+)=(\S+)", text, re.M))
    names = [re.sub(r"\$\{(\w+)\}", lambda m: args.get(m[1], ""), n) for n in re.findall(r"^FROM (\S+)", text, re.M)]
    return [n for n in names if "/" in n]


def hardened(image: str, *, network: str, memory: str, tmpfs: list[str] | None = None,
             entrypoint: str | None = None) -> list[str]:
    cmd = ["docker", "run", "--rm", "--name", f"city-scan-{secrets.token_hex(4)}", "--read-only",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512",
           "--memory", memory, "--memory-swap", memory, "--network", network, "--label", "city.managed=true",
           "--label", "city.role=scanner", "--pull", "never"]
    for t in ["/tmp:exec,mode=1777"] + (tmpfs or []):
        cmd += ["--tmpfs", t]
    if entrypoint:
        cmd += ["--entrypoint", entrypoint]
    return cmd + [image]


def json_after(out: str, marker: str):
    """The JSON a scanner printed after a marker line (its own output comes first)."""
    _, sep, rest = out.partition(marker)
    if not sep:
        return None
    try:
        return json.JSONDecoder().raw_decode(rest.strip())[0]
    except ValueError:
        return None


async def testssl(run: TestRun, url: str, network: str = "city_egress") -> dict:
    """TLS settings of the public site. The whole URL, not just the host: testssl.sh
    reads its HTTP headers (HSTS and the others) from the city's page, not from
    whatever the host's root serves."""
    if not url:
        return {}
    parts = urlsplit(url)
    target = f"https://{parts.netloc}{parts.path or '/'}"      # "host:443/path" would test "/" only
    run.log(f"testssl.sh on {target}")
    cmd = hardened(TESTSSL, network=network, memory="512m", entrypoint="sh") + [
        "-c", "testssl.sh --quiet --warnings off --color 0 --sneaky --jsonfile /tmp/out.json "
              f"{shlex.quote(target)} >/dev/null 2>&1; echo CITY-JSON; cat /tmp/out.json"]
    async with scanner_image(TESTSSL):
        code, out = await run_cmd(cmd, timeout=900, keep=None)
    data = json_after(out, "CITY-JSON")
    if not isinstance(data, list):
        run.log(f"testssl.sh gave no report (exit {code}): {out[-400:]}")
        return {"error": f"no report (exit {code})"}
    counts: dict[str, int] = {}
    for item in data:
        sev = TESTSSL_SEVERITY.get(str(item.get("severity", "")).upper())
        if not sev:
            continue
        counts[sev] = counts.get(sev, 0) + 1
        ident = str(item.get("id", ""))[:80]
        run.find(f"tls:{ident}", sev, f"TLS: {ident}: {str(item.get('finding', ''))[:160]}",
                 f"testssl.sh on {target} ({item.get('ip', '')}). CVE: {item.get('cve', '') or 'none'}.")
    run.log(f"testssl.sh: {sum(counts.values())} finding(s) {counts}")
    return counts


def zap_alerts(run: TestRun, report: dict, prefix: str, where: str, scope: str | None = None) -> dict:
    """ZAP's alerts as findings. With scope (the city's URL), only what ZAP saw
    under it counts: the host's root, robots.txt and sitemap.xml belong to
    whatever else nginx serves on the VM, not to the city."""
    counts: dict[str, int] = {}
    outside = []
    for site in report.get("site") or []:
        for alert in site.get("alerts") or []:
            instances = alert.get("instances") or []
            name = str(alert.get("name") or alert.get("alert"))[:160]
            if scope and instances:
                instances = [i for i in instances if in_scope(str(i.get("uri", "")), scope)]
                if not instances:
                    outside.append(name)
                    continue
            sev = ZAP_RISK.get(str(alert.get("riskcode", "")), "info")
            counts[sev] = counts.get(sev, 0) + 1
            uris = ", ".join(sorted({str(i.get("uri", "")) for i in instances})[:5])
            ident = alert.get("alertRef") or alert.get("pluginid") or alert.get("name", "")
            run.find(f"{prefix}:{ident}", sev, f"ZAP: {name}",
                     f"{where}. {len(instances)} instance(s): {uris[:600]}. "
                     f"Solution: {strip_html(alert.get('solution', ''))[:600]}")
    if outside:
        run.log(f"ignored, seen only outside the city's path: {', '.join(sorted(set(outside)))}")
    return counts


def in_scope(uri: str, scope: str) -> bool:
    base = scope.rstrip("/")
    return uri == base or uri.startswith(base + "/") or uri.startswith(base + "?")


def strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", str(text)).strip()


async def zap_baseline(run: TestRun, url: str, network: str = "city_egress", minutes: int = 15) -> dict:
    run.log(f"ZAP baseline scan of {url} (passive, forms never posted)")
    cmd = hardened(ZAP, network=network, memory="2g", tmpfs=["/zap/wrk:uid=1000,gid=1000",
                                                              "/home/zap:uid=1000,gid=1000,exec"],
                   entrypoint="sh") + [
        "-c", f"zap-baseline.py -t {shlex.quote(url)} -J report.json -I -m 3 -T {minutes} -z '{ZAP_PASSIVE_OPTIONS}'"
              " >/tmp/zap.log 2>&1; echo \"zap exit $?\"; tail -5 /tmp/zap.log; echo CITY-JSON;"
              " cat /zap/wrk/report.json"]
    async with scanner_image(ZAP):
        code, out = await run_cmd(cmd, timeout=(minutes + 10) * 60, keep=None)
    report = json_after(out, "CITY-JSON")
    if not isinstance(report, dict):
        run.log(f"ZAP gave no report (exit {code}): {out[-600:]}")
        return {"error": f"no report (exit {code})"}
    counts = zap_alerts(run, report, "zap", f"ZAP baseline of {url}", scope=url)
    run.log(f"ZAP baseline: {counts}")
    return counts


def nuclei_results(run: TestRun, out: str, where: str) -> dict:
    counts: dict[str, int] = {}
    seen = set()
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or not item.get("template-id"):
            continue                                       # a stats line, not a result
        info = item.get("info") or {}
        sev = NUCLEI_SEVERITY.get(str(info.get("severity", "")).lower(), "info")
        ident = str(item.get("template-id", ""))[:100]
        if (ident, sev) in seen:
            continue
        seen.add((ident, sev))
        counts[sev] = counts.get(sev, 0) + 1
        run.find(f"nuclei:{ident}", sev, f"Nuclei: {str(info.get('name', ident))[:160]}",
                 f"{where}: {str(item.get('matched-at', ''))[:300]}")
    return counts
