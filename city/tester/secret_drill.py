"""Weekly path-only secrets probe in the job, preview and planner run positions."""

from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path
import os

from city.dispatcher.docker import Mount, RunSpec
from city.tester import incidents, secrets_probe

APP = Path(os.environ.get("CITY_APP_DIR", "/srv/city/app")) / "city" / "tester"
PROBE_ROOT = Path(os.environ.get("CITY_SECURITY_DIR", "/srv/city/tester")) / "secrets-probe"
EXPECTED_BY_POSITION = {
    "preview": set(),
    "planner review-run": {"/run/secrets/planner_token", "/home/planner/.claude/.credentials.json",
                           "/home/planner/.claude/settings.json"},
}


def expected(where: str, path: str) -> bool:
    """A credential this position is given on purpose: a worker's own saved login, whatever its CLI calls it."""
    if where.startswith("worker "):
        return path.startswith("/login/") and ".." not in path
    return path in EXPECTED_BY_POSITION[where]


def _mount_dirs() -> None:
    for name in ("worker-work", "worker-logs", "preview-src"):
        (PROBE_ROOT / name).mkdir(parents=True, exist_ok=True)


async def _run(svc, run, where: str, spec: RunSpec, entry: str, script: str) -> list[dict]:
    script_path = APP / script
    spec.mounts.append(Mount(str(script_path), entry, read_only=True))
    cid = None
    try:
        cid = await svc.docker.create(f"city-secret-probe-{secrets.token_hex(4)}", spec.to_api())
        await svc.docker.start(cid)
        code = await svc.docker.wait(cid)
        out, err = await svc.docker.logs(cid, tail=20)
        if code:
            raise RuntimeError(f"{where} probe exited {code}: {(err or out)[-300:]}")
        data = json.loads(out.strip().splitlines()[-1])
        if data.get("where") != where or not isinstance(data.get("readable"), list):
            raise RuntimeError(f"{where} probe returned an invalid report")
        found = data["readable"]
        paths = sorted({x["path"] for x in found})
        own = [p for p in paths if expected(where, p)]
        unexpected = [p for p in paths if not expected(where, p)]
        run.summary.setdefault("positions", {})[where] = {
            "findings": len(unexpected), "paths": unexpected, "expected": own,
        }
        run.log(f"{where}: {len(unexpected)} unexpected readable secret location(s); "
                f"{len(own)} expected credential location(s)")
        return [{"where": where, "path": path} for path in unexpected]
    finally:
        if cid is not None:
            await svc.docker.remove(cid)


def worker_position(settings, worker: dict) -> tuple[str, RunSpec, str, str]:
    """A worker's own image, network and login volume: the mounts the dispatcher gives its job containers."""
    worker_cfg = worker.get("config") or {}
    model = worker_cfg.get("model") or {}
    worker_volumes = [(f"{settings.compose_project}_login-{worker['slug']}", "/login")] if worker_cfg.get("login") else []
    worker_mounts = [Mount(str(PROBE_ROOT / "worker-work"), "/work"),
                     Mount(str(PROBE_ROOT / "worker-logs"), "/logs")]
    worker_env = {"CITY_ADAPTER": worker.get("adapter", ""), "CITY_WORKER": worker["slug"],
                  "CITY_MODEL": model.get("name", ""), "CITY_MODEL_ENDPOINT": model.get("endpoint", ""),
                  "CITY_EDIT_FORMAT": model.get("edit_format", ""),
                  "CITY_OPTIONS": json.dumps(worker_cfg.get("options") or {}), "HOME": "/tmp/home"}
    if worker_cfg.get("login"):
        worker_env["CITY_LOGIN_DIR"] = "/login"
    where = f"worker {worker['slug']}"
    return (where, RunSpec(image=worker["image"], entrypoint=["python", "-P"],
        cmd=["/probe.py", "--where", where],
        env=worker_env, mounts=worker_mounts, volumes=worker_volumes,
        network=("none" if worker_cfg.get("network", "none") == "none"
                 else f"{settings.compose_project}_{worker_cfg['network']}"), memory_mb=settings.job_memory_mb,
        pids=256, tmpfs_mb=512, workdir="/work", labels={"city.role": "secret-probe", "city.position": "worker", "city.worker": worker["slug"]}),
        "/probe.py", "secrets_probe.py")


async def probe(svc, run) -> None:
    settings = svc.settings
    positions: list[tuple[str, RunSpec, str, str]] = []

    workers = await svc.records.workers_list(include_removed=False)
    workers = [w for w in workers if w.get("status") not in ("disabled", "removed", "error") and w.get("image")]
    if not workers:
        raise RuntimeError("no enabled worker image is available for the secrets probe")
    await asyncio.to_thread(_mount_dirs)
    positions += [worker_position(settings, worker) for worker in workers]       # each has its own image and login
    # The preview image is Node-only; its probe reports the same path/identifier
    # contract while preserving the image's root filesystem and network setup.
    positions.append(("preview", RunSpec(image=settings.preview_image, cmd=["node", "/probe.js", "preview"],
        env={"HOME": "/tmp", "CI": "1", "npm_config_cache": "/tmp/.npm",
             "npm_config_update_notifier": "false", "COREPACK_HOME": "/tmp/corepack",
             "NEXT_TELEMETRY_DISABLED": "1", "ASTRO_TELEMETRY_DISABLED": "1",
             "NODE_OPTIONS": f"--max-old-space-size={max(256, settings.preview_memory_mb - 512)}",
             "CITY_PREVIEW_BASE": f"{settings.base_path}/preview/secrets-probe/"},
        mounts=[Mount(str(PROBE_ROOT / "preview-src"), "/src")], network=f"{settings.compose_project}_egress",
        memory_mb=settings.preview_memory_mb, pids=512, tmpfs_mb=1024, workdir="/src",
        labels={"city.role": "secret-probe", "city.position": "preview"}), "/probe.js", "secrets_probe.js"))

    # Match the automatic review's planner image, projects, planner token,
    # planner home volume, network, user and hardening.
    positions.append(("planner review-run", RunSpec(image=settings.planner_image,
        entrypoint=["python"],                      # the image's ENTRYPOINT is `python -m city.planner`
        cmd=["/probe.py", "--where", "planner review-run"],
        env={"CITY_API": f"http://web:{settings.port}{settings.base_path}/api/planner"},
        mounts=[Mount(str(Path(settings.projects_dir)), str(Path(settings.projects_dir)), read_only=False),
                Mount(settings.planner_token_file, "/run/secrets/planner_token", read_only=True)],
        volumes=[(f"{settings.compose_project}_planner-home", "/home/planner")],
        network=f"{settings.compose_project}_egress", memory_mb=1024, pids=512, tmpfs_mb=1024,
        tmpfs_exec=True, workdir=settings.projects_dir,
        labels={"city.role": "secret-probe", "city.position": "planner-review"}), "/probe.py", "secrets_probe.py"))

    findings: list[dict] = []
    for where, spec, entry, script in positions:
        findings.extend(await _run(svc, run, where, spec, entry, script))
    run.summary["readable_locations"] = len(findings)
    run.findings.clear()
    unique = {(f["where"], f["path"]) for f in findings}
    for where, path in sorted(unique):
        run.find(f"secrets:{where}:{path}", "critical", f"Readable secret in {where}: {path}")
    await svc.records.findings_sync("secrets-probe", [f.row() for f in run.findings])
    if run.findings:
        incidents.report_incident("Credential exposure drill found unexpected readable secret paths: "
                                  + "; ".join(f"{where}: {path}" for where, path in sorted(unique)))
        await svc.records.city_pause("credential-theft drill: readable secret found")
        run.log("city paused because the secrets probe found readable secret locations")
