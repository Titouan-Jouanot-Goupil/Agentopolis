"""The scan: Trivy on the VM's package list and on every city image.

The VM's packages come from a copy the host's reporter makes (ops/status.py
vm-snapshot, as the city user): no container mounts anything of the VM outside
/srv/city. Findings go to the vulns table; findings no longer seen are marked
patched.
"""

from __future__ import annotations

import hashlib
import json
import time

from city.security import images as cat
from city.security import report, trivy
from city.security.compose import APP, WORKDIR, Compose

VM_DIR = WORKDIR / "vm"
VM_ROOT = VM_DIR / "root"
SBOM_DIR = WORKDIR / "sbom"
SBOM_DAYS = 7


def vm_info() -> dict:
    try:
        data = json.loads((VM_DIR / "info.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


async def city_images(project_dir=APP) -> list[cat.CityImage]:
    return cat.catalog(await Compose(project_dir).config())


async def image_report(docker, img: cat.CityImage) -> dict | None:
    """Trivy's report on an image, None when it is not built. The scanner images are built for a test
    and removed after it: their list of packages is kept, so each night looks for new findings in it
    without building gigabytes again. The list is made again when the recipe changes, or each week."""
    if "scanners" not in img.profiles:
        return await trivy.scan_image(img.tag) if await docker.image_inspect(img.tag) else None
    sbom = SBOM_DIR / f"{img.name}-{hashlib.sha256(img.dockerfile.read_bytes()).hexdigest()[:12]}.json"
    if not sbom.is_file() or time.time() - sbom.stat().st_mtime > SBOM_DAYS * 86400:
        there = await docker.image_inspect(img.tag)
        if not there:
            code, out = await Compose(APP)("--profile", "scanners", "build", img.build_service, timeout=3600)
            if code != 0:
                raise trivy.TrivyError("could not build scanner image: " + out[-300:])
        try:
            await trivy.save_sbom(img.tag, sbom)
        finally:
            if not there:                       # a test may be using the one that was there
                await docker.image_remove(img.tag)
        for old in SBOM_DIR.glob(f"{img.name}-*.json"):
            if old != sbom:
                old.unlink()
    return await trivy.scan_sbom(sbom)


async def scan(docker, records, trigger: str, log=print) -> dict:
    scan_id = await records.scan_start(trigger)
    lines: list[str] = []

    def say(line: str) -> None:
        lines.append(line)
        log(line)

    summary: dict[str, dict] = {}
    errors = 0
    try:
        await trivy.update_db()
        say(f"{await trivy.version()}, database up to date")
    except trivy.TrivyError as exc:
        say(str(exc))
        await records.scan_finish(scan_id, "failed", {"error": str(exc)}, "\n".join(lines))
        return {"error": str(exc)}

    components = ["vm"]
    pushed, why = await report.wait_pushed(report.request("vm-snapshot", "fresh package list"), timeout=30)
    if not pushed:
        say(f"vm: no fresh package list from the host ({why}): scanning the last one")
    if (VM_ROOT / "var" / "lib" / "dpkg" / "status").is_file():
        try:
            rows = trivy.findings(await trivy.scan_rootfs(str(VM_ROOT)))
            change = await records.vulns_record("vm", rows)
            summary["vm"] = {**trivy.counts(rows), **change}
            say(f"vm: {len(rows)} findings ({change['new']} new, {change['patched']} fixed since the last scan)")
        except trivy.TrivyError as exc:
            errors += 1
            summary["vm"] = {"error": str(exc)[:300]}
            say(f"vm: {exc}")
    else:
        summary["vm"] = {"error": "no package list from the host yet: ops/status.py vm-snapshot writes it"}
        say("vm: " + summary["vm"]["error"])
    info = vm_info()
    if info:
        await records.state_set("vm_host", info)

    try:
        images = await city_images()
    except Exception as exc:  # noqa: BLE001
        say(f"images: could not read compose.yaml: {exc}")
        images = []
        errors += 1
    for img in images:
        components.append(img.component)
        try:
            found = await image_report(docker, img)
        except trivy.TrivyError as exc:
            errors += 1
            summary[img.component] = {"error": str(exc)[:300]}
            say(f"{img.name}: {exc}")
            continue
        if found is None:
            summary[img.component] = {"error": "not built"}
            continue
        rows = trivy.findings(found)
        change = await records.vulns_record(img.component, rows)
        summary[img.component] = {**trivy.counts(rows), **change, "fixable": len(trivy.fixable(rows))}
        say(f"{img.name}: {len(rows)} findings, {summary[img.component]['fixable']} fixable"
            f" ({change['new']} new, {change['patched']} fixed)")
    if images:
        await records.vulns_forget(components)
    result = "ok" if not errors else ("partial" if len(summary) > errors else "failed")
    await records.scan_finish(scan_id, result, summary, "\n".join(lines))
    return summary
