"""Preview builds: each job's version of a site, for its page on the website.

1. A git container exports the job's branch, as committed, to a fresh folder
   (<project>/preview/<id>/src): the build never runs in the job's workspace.
2. The project's install and build commands (confirmed by an admin on the
   project's page) run in a short-lived hardened container from the preview
   image: the same user as every city container, read-only root, no
   capabilities, a memory cap, the internet for the package registry, and only
   that folder mounted. A build counts toward max_running. The dependencies
   come from the shared install of the lockfile (city/dispatcher/deps.py),
   mounted read-only: only the build runs, without the internet.
3. The output folder's regular files (never a link, a device or a pipe; with
   a size and file cap) are copied to /srv/city/previews/<id>, which the web
   container serves read-only behind the admin login.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import stat
from pathlib import Path

from city.dispatcher import deps
from city.dispatcher.docker import Mount, RunSpec

log = logging.getLogger("city.dispatcher.previews")

MAX_FILES = 20_000
MAX_BYTES = 300 * 1024 * 1024
SKIP_DIRS = {".git", "node_modules"}


class PreviewError(Exception):
    pass


def safe_output(src: Path, output_dir: str) -> Path:
    """The output folder inside the exported copy; never a path out of it."""
    rel = (output_dir or ".").strip().strip("/") or "."
    if rel.startswith("..") or "/../" in f"/{rel}/":
        raise PreviewError(f"the output folder {output_dir!r} must be inside the repository")
    out = src / rel
    if out.is_symlink() or not out.is_dir():
        raise PreviewError(f"the build left no folder {rel!r}: check the project's output folder")
    if src.resolve() not in (out.resolve(), *out.resolve().parents):
        raise PreviewError(f"the output folder {output_dir!r} leads out of the repository")
    return out


def copy_site(out: Path, dest: Path) -> tuple[int, int]:
    """Copy the regular files of `out` to `dest` (replaced at the end, in one rename).
    Returns (files, bytes)."""
    tmp = dest.with_name(dest.name + ".new")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(mode=0o750)
    files = size = 0
    for root, dirs, names in os.walk(out, followlinks=False):
        here = Path(root)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (here / d).is_symlink())
        target = tmp / here.relative_to(out)
        target.mkdir(mode=0o750, exist_ok=True)
        for name in sorted(names):
            path = here / name
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                continue                                   # links, pipes, devices: never served
            files += 1
            size += st.st_size
            if files > MAX_FILES or size > MAX_BYTES:
                shutil.rmtree(tmp)
                raise PreviewError(f"the site is too big for a preview (over {MAX_FILES} files or "
                                   f"{MAX_BYTES // 1024 // 1024} MB)")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as fin, open(target / name, "wb") as fout:
                shutil.copyfileobj(fin, fout)
            os.chmod(target / name, 0o640)
    old = dest.with_name(dest.name + ".old")
    if old.exists():
        shutil.rmtree(old)
    if dest.exists():
        dest.rename(old)
    tmp.rename(dest)
    if old.exists():
        shutil.rmtree(old)
    return files, size


def remove_preview(root: Path, job_id: int) -> None:
    for suffix in ("", ".new", ".old"):
        p = root / f"{job_id}{suffix}"
        if p.exists() and not p.is_symlink():
            shutil.rmtree(p)


def build_script(install: str, build: str) -> str:
    return " && ".join(f"( {c.strip()} )" for c in (install, build) if c and c.strip())


async def run_preview(d, preview: dict) -> None:
    """Build one preview; `d` is the dispatcher (records, docker, settings, git)."""
    job_id = preview["job_id"]
    records, settings = d.records, d.settings
    lines: list[str] = []

    async def say(text: str) -> None:
        lines.append(text)
        await records.preview_output(job_id, "\n".join(lines)[-20_000:])

    job = await records.job_get(job_id)
    if job is None:
        return
    project = await records.project_get(job["project_id"])
    if not job.get("branch"):
        await records.preview_finish(job_id, False, "", "the job has no branch yet: it gets one when a worker claims it")
        return
    pdir = d.projects_root / project["name"]
    work = pdir / "preview" / str(job_id)
    try:
        await say(f"exporting {job['branch']}")
        ok, res, _ = await d.git("export", {"job_id": job_id, "branch": job["branch"]}, pdir, network=False)
        if not ok:
            raise PreviewError(str(res))
        src, head = Path(res["dir"]), res["head"]
        await say(f"commit {head[:12]}")
        async def show(text: str) -> None:
            await records.preview_output(job_id, "\n".join(lines + [text])[-20_000:])

        await build_tree(d, project, src, say, lines, show, f"city-preview-{job_id}",
                         {"city.role": "preview", "city.job": str(job_id)},
                         {"CITY_PREVIEW_BASE": f"{settings.base_path}/preview/{job_id}/"})
        out = safe_output(src, project.get("output_dir") or ".")
        files, size = await asyncio.to_thread(copy_site, out, Path(settings.previews_dir) / str(job_id))
        await say(f"{files} files ({size // 1024} KiB) ready")
        await records.preview_finish(job_id, True, "\n".join(lines)[-20_000:], head=head)
        await records.event(job_id, None, "preview", {"head": head[:12], "files": files})
        log.info("job %s: preview ready (%s files)", job_id, files)
    except PreviewError as exc:
        await records.preview_finish(job_id, False, "\n".join(lines)[-20_000:], str(exc))
        log.info("job %s: preview failed: %s", job_id, exc)
    finally:
        if work.exists() and not work.is_symlink():
            await asyncio.to_thread(shutil.rmtree, work, True)


async def build_tree(d, project: dict, src: Path, say, lines: list[str], show, name: str, labels: dict,
                     env: dict | None = None) -> None:
    """Install (from the shared install when it can) and build one exported tree.
    say(text) adds a line; show(text) shows a live log tail. Raises PreviewError."""
    settings = d.settings
    install, build_cmd = project.get("install_cmd") or "", project.get("build_cmd") or ""
    mounts, extra, held = [Mount(str(src), "/src")], {}, None
    network = "egress"
    try:
        node_modules = await deps.ensure(d, project, src, say)
    except deps.DepsError as exc:
        await say(f"{exc}\nthe shared install failed: installing in the copy instead")
        node_modules = None
    else:
        if node_modules is not None:
            install, network = "", "none"           # nothing to download: no internet for the build
            more, extra = deps.mounts_for(node_modules, "/src")
            mounts += more
            held = deps.hold(d, node_modules)
    try:
        script = build_script(install, build_cmd)
        if not script:
            return
        await say(f"$ {script}")
        rs = RunSpec(
            image=settings.preview_image,
            cmd=["sh", "-c", script],
            env={**deps.node_env(settings), **(env or {}),
                 "NODE_OPTIONS": f"--max-old-space-size={max(256, settings.preview_memory_mb - 512)}"},
            mounts=mounts,
            network=d.net(network) if network != "none" else "none",
            memory_mb=settings.preview_memory_mb,
            pids=512,
            tmpfs_mb=1024,
            tmpfs_extra=extra,
            workdir="/src",
            labels=labels,
        )
        if not await d.image_ready(settings.preview_image):
            raise PreviewError(f"image {settings.preview_image} is not built: docker compose --profile workers build preview")
        code, timed_out, text = await deps.run_container(d, rs, name, settings.preview_minutes, show)
    finally:
        deps.release(d, held)
    lines.append(text)
    if timed_out:
        raise PreviewError(f"the build took longer than {settings.preview_minutes} minutes")
    if code != 0:
        raise PreviewError(f"the build failed (exit code {code}): see its log")
