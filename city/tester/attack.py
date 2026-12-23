"""The weekly attack scan, on a throwaway copy of the stack, never the live city.

attack.yaml (next to this file): its own database on tmpfs, throwaway secrets, an
internal network with no internet and no published port, no mount of live
data. A test admin is created in it; then the tester's own probe (login
lockout, CSRF, session, path traversal), a ZAP full scan and Nuclei run
against it, and the stack is removed. Job claims are held meanwhile, to keep
memory free.
"""

from __future__ import annotations

import os
import re
import secrets

from pathlib import Path

from city.security.compose import Compose
from city.tester import scanners
from city.tester.run import WORKDIR, TestRun

PROJECT = "city-attack"
STACK = Path(__file__).with_name("attack.yaml")     # the tester's own harness, not the code under test
TARGET = "http://web:3032/city"
ZAP_MINUTES = 30


def write_secrets(folder: str = "attack") -> str:
    sdir = WORKDIR / folder
    sdir.mkdir(parents=True, exist_ok=True)
    for name in ("db_password", "session_key"):
        path = sdir / name
        path.write_text(secrets.token_urlsafe(32) + "\n")
        os.chmod(path, 0o640)
    return str(sdir)


def probe_results(run: TestRun, out: str) -> dict:
    import json

    passed = failed = 0
    for line in out.splitlines():
        if not line.startswith("PROBE "):
            continue
        try:
            item = json.loads(line[6:])
        except ValueError:
            continue
        if item.get("ok"):
            passed += 1
            continue
        failed += 1
        run.find(f"probe:{item.get('test')}", item.get("severity", "high"),
                 f"Attack probe failed: {item.get('test')}", f"{item.get('detail')} (on the throwaway copy)")
    return {"passed": passed, "failed": failed}


async def attack(svc, run: TestRun) -> None:
    secrets_dir = write_secrets()
    stack = Compose(Path(secrets_dir), [STACK], project=PROJECT)
    env = {"ATTACK_SECRETS": secrets_dir, "ATTACK_APP": "city-app:latest", "ATTACK_DB": "city-db:latest"}
    app = await svc.docker.image_inspect("city-app:latest")
    run.summary["image"] = ((app or {}).get("Id") or "unknown")[:19]
    run.log(f"throwaway copy of the live images (city-app {run.summary['image']})")
    try:
        await stack("down", "-v", "--remove-orphans", timeout=120, env=env)
        code, out = await stack("up", "-d", "--wait", "--wait-timeout", "180", "--pull", "never", "db", "web",
                                timeout=300, env=env)
        if code != 0:
            run.log(out[-1500:])
            raise RuntimeError("the throwaway copy did not start healthy")
        code, out = await stack("exec", "-T", "web", "city", "admin", "create", "attacker", "--generate",
                                timeout=60, env=env)
        m = re.search(r"store it in your password manager\):\s*\n(\S+)", out)
        if code != 0 or not m:
            raise RuntimeError("could not create the test admin: " + out[-300:])
        password = m.group(1)
        run.log("test admin created on the throwaway copy")

        run.log("probe: login lockout, CSRF, session, path traversal")
        code, out = await stack("run", "--rm", "--pull", "never", "-e", f"PROBE_PASSWORD={password}", "probe",
                                timeout=600, env=env)
        run.summary["probe"] = probe_results(run, out)
        run.log(f"probe: {run.summary['probe']}")
        await run.flush(force=True)

        run.log(f"ZAP full scan of the throwaway copy (at most {ZAP_MINUTES} minutes)")
        async with scanners.scanner_image(scanners.ZAP):
            code, out = await stack("run", "--rm", "--pull", "never", "zap", timeout=(ZAP_MINUTES + 15) * 60,
                                    env=env)
        report = scanners.json_after(out, "CITY-JSON")
        if isinstance(report, dict):
            run.summary["zap"] = scanners.zap_alerts(run, report, "zap", "ZAP full scan of the throwaway copy")
        else:
            run.summary["zap"] = {"error": f"no report (exit {code})"}
            run.log(out[-800:])
        run.log(f"ZAP: {run.summary['zap']}")
        await run.flush(force=True)

        run.log("Nuclei on the throwaway copy")
        async with scanners.scanner_image(scanners.NUCLEI):
            code, out = await stack("run", "--rm", "--pull", "never", "nuclei", timeout=45 * 60, env=env)
        run.summary["nuclei"] = scanners.nuclei_results(run, out, "the throwaway copy")
        run.log(f"Nuclei: {run.summary['nuclei']} (exit {code})")
    finally:
        await stack("down", "-v", "--remove-orphans", timeout=180, env=env)
        run.log("throwaway copy removed")
