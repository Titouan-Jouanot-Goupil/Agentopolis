"""Dependencies installed once per lockfile and shared read-only (0.9.6).

A project with an install command (its preview settings) and a package.json
gets its node_modules from <deps_dir>/<project>/<key>/node_modules:

- key: a hash of the install command, the preview image, package.json and the
  lockfiles. A job that changes none of them reuses the same install.
- missing: the install command runs once, in a hardened container from the
  preview image (the internet for the registry, no secret mounted), in a folder
  holding only the manifest files. It installs into <key>.partial, renamed to
  <key> when it succeeded: a half install is never used.
- then it is mounted read-only at node_modules in previews, build checks and
  job containers, with in-memory folders over the caches tools write in there.
  Nothing downloads in those containers, and a worker without internet (a local
  model) can build too.

Workspaces (monorepos) and Yarn Plug'n'Play are left alone: their install needs
the whole tree, so previews install in the copy as before and jobs get none.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import time
from pathlib import Path

from city.dispatcher.docker import Mount, RunSpec

log = logging.getLogger("city.dispatcher.deps")

MANIFESTS = ("package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock",
             ".npmrc", ".yarnrc.yml", ".nvmrc")
# Caches tools write inside node_modules (webpack and babel, Vite, Astro): in-memory folders there.
WRITABLE = (".cache", ".vite", ".vite-temp", ".astro")
WRITABLE_MB = 256
MAX_MANIFEST = 20 * 1024 * 1024


class DepsError(Exception):
    pass


def node_env(settings) -> dict[str, str]:
    """What every Node container the city starts gets: caches in /tmp, no telemetry."""
    return {"HOME": "/tmp", "CI": "1", "npm_config_cache": "/tmp/.npm", "npm_config_update_notifier": "false",
            "COREPACK_HOME": "/tmp/corepack", "NEXT_TELEMETRY_DISABLED": "1", "ASTRO_TELEMETRY_DISABLED": "1"}


def manifests(tree: Path) -> dict[str, bytes] | None:
    """The manifest files of a single-package tree, or None when the cache cannot serve it."""
    pkg = tree / "package.json"
    if pkg.is_symlink() or not pkg.is_file():
        return None
    if (tree / "pnpm-workspace.yaml").exists() or (tree / ".pnp.cjs").exists() or (tree / ".yarn").is_dir():
        return None
    files: dict[str, bytes] = {}
    for name in MANIFESTS:
        f = tree / name
        if f.is_symlink() or not f.is_file():
            continue
        if f.stat().st_size > MAX_MANIFEST:
            raise DepsError(f"{name} is larger than {MAX_MANIFEST // 1024 // 1024} MB")
        files[name] = f.read_bytes()
    try:
        data = json.loads(files["package.json"])
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("workspaces"):
        return None
    return files


def cache_key(install_cmd: str, image_id: str, files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for part in (b"city-deps-1", install_cmd.strip().encode(), image_id.encode()):
        h.update(part + b"\0")
    for name in sorted(files):
        h.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    return h.hexdigest()[:24]


def mounts_for(node_modules: Path, root: str) -> tuple[list[Mount], dict[str, int]]:
    """The read-only node_modules at <root>/node_modules, and its writable cache folders."""
    target = f"{root.rstrip('/')}/node_modules"
    return ([Mount(str(node_modules), target, read_only=True)],
            {f"{target}/{w}": WRITABLE_MB for w in WRITABLE})


def install_script(install_cmd: str) -> str:
    makedirs = " ".join(f"node_modules/{w}" for w in WRITABLE)
    return (f"( {install_cmd.strip()} ) && test -d node_modules && mkdir -p {makedirs}"
            " && echo CITY-DEPS-OK")


def project_root(settings, project: str) -> Path:
    return Path(settings.deps_dir) / project


def prune_project(root: Path, keep: int, in_use: set[str] = frozenset()) -> list[str]:
    """Keep the `keep` most recently used installs of one project; remove the rest
    and any leftover partial install. Returns the names removed."""
    if not root.is_dir():
        return []
    done, removed = [], []
    for entry in root.iterdir():
        if entry.is_symlink():
            continue
        if entry.name.endswith(".partial"):
            if entry.name[:-8] not in in_use:
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(entry.name)
        elif (entry / "node_modules").is_dir():
            done.append(entry)
        elif entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)          # a broken install
            removed.append(entry.name)
    done.sort(key=lambda e: (e / ".used").stat().st_mtime if (e / ".used").exists() else e.stat().st_mtime,
              reverse=True)
    for entry in done[keep:]:
        if entry.name not in in_use:
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


def prune_gone(deps_dir: Path, projects: set[str]) -> list[str]:
    """Remove the installs of projects that no longer exist."""
    if not deps_dir.is_dir():
        return []
    removed = []
    for entry in deps_dir.iterdir():
        if entry.is_dir() and not entry.is_symlink() and entry.name not in projects:
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


def touch(path: Path) -> None:
    try:
        (path / ".used").touch()
    except OSError:
        pass


async def run_container(d, rs: RunSpec, name: str, minutes: int, on_log=None) -> tuple[int, bool, str]:
    """Start a short-lived container and wait for it. Returns (exit code, timed out, log tail).
    on_log(text) gets the log tail every 2 seconds."""
    cid = await d.docker.create(f"{name}-{int(time.time()) % 100000}", rs.to_api())
    timed_out = False
    try:
        await d.docker.start(cid)
        waiter = asyncio.create_task(d.docker.wait(cid))
        deadline = time.monotonic() + minutes * 60
        while True:
            done, _ = await asyncio.wait({waiter}, timeout=2.0)
            if done:
                break
            if on_log:
                out, err = await d.docker.logs(cid, tail=80)
                await on_log(d.clean_log(out + err))
            if time.monotonic() > deadline and not timed_out:
                timed_out = True
                await d.docker.kill(cid)
        code = waiter.result()
        out, err = await d.docker.logs(cid, tail=200)
    finally:
        await d.remove_quietly(cid)
    return code, timed_out, d.clean_log(out + err)


async def ensure(d, project: dict, tree: Path, say=None) -> Path | None:
    """The shared node_modules for this tree, installed first if needed; None when
    the project has no install command or the tree is not one the cache serves.
    Raises DepsError when the install fails."""
    settings = d.settings
    install = (project.get("install_cmd") or "").strip()
    if not install or project.get("output_dir") is None:
        return None
    files = await asyncio.to_thread(manifests, tree)
    if files is None:
        return None
    image = await d.docker.image_id(settings.preview_image)
    if image is None:
        raise DepsError(f"image {settings.preview_image} is not built: docker compose --profile workers build preview")
    key = cache_key(install, image, files)
    root = project_root(settings, project["name"])
    final = root / key
    lock = d.deps_locks.setdefault(f"{project['name']}/{key}", asyncio.Lock())
    async with lock:
        if (final / "node_modules").is_dir():
            touch(final)
            if say:
                await say(f"dependencies: shared install {key[:12]} (read-only)")
            return final / "node_modules"
        partial = root / f"{key}.partial"
        await asyncio.to_thread(_fresh_dir, partial, files)
        if say:
            await say(f"dependencies: installing once for this lockfile ({key[:12]}): $ {install}")
        rs = RunSpec(
            image=settings.preview_image,
            cmd=["sh", "-c", install_script(install)],
            env={**node_env(settings),
                 "NODE_OPTIONS": f"--max-old-space-size={max(256, settings.preview_memory_mb - 512)}"},
            mounts=[Mount(str(partial), "/deps")],
            network=d.net("egress"),
            memory_mb=settings.preview_memory_mb,
            pids=512,
            tmpfs_mb=1024,
            workdir="/deps",
            labels={"city.role": "deps", "city.project": project["name"]},
        )
        started = time.monotonic()
        code, timed_out, text = await run_container(d, rs, "city-deps", settings.preview_minutes)
        if timed_out or code != 0 or "CITY-DEPS-OK" not in text or not (partial / "node_modules").is_dir():
            await asyncio.to_thread(shutil.rmtree, partial, True)
            why = (f"took longer than {settings.preview_minutes} minutes" if timed_out
                   else f"failed (exit code {code})")
            raise DepsError(f"installing the dependencies {why}:\n{text[-3000:]}")
        await asyncio.to_thread(_promote, partial, final)
        touch(final)
        log.info("project %s: dependencies %s installed in %.0f s", project["name"], key[:12],
                 time.monotonic() - started)
        if say:
            await say(f"dependencies installed in {time.monotonic() - started:.0f} s")
        removed = await asyncio.to_thread(prune_project, root, settings.deps_keep, busy_keys(d, project["name"]))
        if removed:
            log.info("project %s: old dependency installs removed: %s", project["name"], ", ".join(removed))
        return final / "node_modules"


def busy_keys(d, project: str) -> set[str]:
    """Installs of a project that are being made or are mounted in a running container."""
    held = {k for k, n in d.deps_in_use.items() if n > 0} | {k for k, lock in d.deps_locks.items() if lock.locked()}
    return {k.split("/", 1)[1] for k in held if k.startswith(project + "/")}


def hold(d, node_modules: Path) -> str:
    """Mark an install as mounted (never pruned meanwhile); give the result to release()."""
    key = f"{node_modules.parent.parent.name}/{node_modules.parent.name}"
    d.deps_in_use[key] = d.deps_in_use.get(key, 0) + 1
    return key


def release(d, key: str | None) -> None:
    if key and d.deps_in_use.get(key, 0) > 0:
        d.deps_in_use[key] -= 1
        if not d.deps_in_use[key]:
            del d.deps_in_use[key]


def _fresh_dir(path: Path, files: dict[str, bytes]) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, mode=0o770)
    os.chmod(path.parent, 0o770)
    for name, data in files.items():
        (path / name).write_bytes(data)


def _promote(partial: Path, final: Path) -> None:
    for name in MANIFESTS:                     # only node_modules stays
        (partial / name).unlink(missing_ok=True)
    if final.exists():
        shutil.rmtree(final)
    partial.rename(final)
