"""Selection and filesystem operations for finished job cleanup."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

DONE = {"accepted", "cancelled", "failed", "split"}
NOT_DONE = {"ready", "waiting_input", "claimed", "in_review", "retry"}
log = logging.getLogger("city.dispatcher.cleanup")


def select_jobs(jobs: list[dict], days: int, now: datetime | None = None) -> list[dict]:
    """Select old terminal jobs that no unfinished job still references."""
    if days == 0:
        return []
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    protected = set()
    for job in jobs:
        if job.get("status") in NOT_DONE:
            protected.update(job.get("depends_on") or [])
            if job.get("parent_id") is not None:
                protected.add(job["parent_id"])
    result = []
    for job in jobs:
        if job.get("status") not in DONE or job["id"] in protected:
            continue
        finished = job.get("finished_at") or job.get("updated_at")
        if finished and finished.tzinfo is None:
            finished = finished.replace(tzinfo=UTC)
        if finished and finished < cutoff:
            result.append(job)
    return result


def old_preview_ids(jobs: list[dict], days: int, now: datetime | None = None) -> set[int]:
    """Finished jobs whose previews have outlived their review window."""
    if days == 0:
        return set()
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    result = set()
    for job in jobs:
        if job.get("status") not in DONE:
            continue
        finished = job.get("finished_at") or job.get("updated_at")
        if finished and finished.tzinfo is None:
            finished = finished.replace(tzinfo=UTC)
        if finished and finished < cutoff:
            result.add(int(job["id"]))
    return result


def _under(root: Path, path: Path) -> Path:
    root = root.resolve()
    resolved = path.resolve()
    if resolved == root or root not in resolved.parents:
        raise ValueError(f"cleanup path outside projects directory: {path}")
    return resolved


def append_archive(root: Path, job: dict, now: datetime | None = None) -> Path:
    archive = _under(root, root / ".archive" / "jobs.jsonl")
    archive.parent.mkdir(parents=True, exist_ok=True)
    line = {key: job.get(key) for key in ("id", "project_name", "title", "status", "branch", "base_commit", "finished_at")}
    line["project"] = line.pop("project_name")
    line["outcome"] = (job.get("report") or {}).get("outcome")
    line["deleted_at"] = (now or datetime.now(UTC)).isoformat()
    with archive.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, default=lambda v: v.isoformat() if hasattr(v, "isoformat") else str(v)) + "\n")
    return archive


def prune_archive(root: Path, days: int, now: datetime | None = None) -> int:
    if days == 0:
        return 0
    archive = _under(root, root / ".archive" / "jobs.jsonl")
    if not archive.is_file():
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    kept = []
    removed = 0
    for raw in archive.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(raw)
            at = datetime.fromisoformat(entry["deleted_at"])
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            if at < cutoff:
                removed += 1
                continue
        except (ValueError, KeyError, TypeError):
            pass
        kept.append(raw)
    archive.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
    return removed


def workspaces(root: Path) -> dict[int, Path]:
    """Every job workspace on the disk: {job id: <project>/work/<id>}."""
    return {int(p.name): p for p in root.glob("*/work/*") if p.name.isdigit() and p.is_dir() and not p.is_symlink()}


def remove_workspace(root: Path, path: Path) -> None:
    shutil.rmtree(_under(root, path))


def remove_job_files(root: Path, job: dict) -> list[str]:
    """Remove a job's logs/work folders and its merged job branches."""
    project = str(job.get("project_name") or "")
    if not project or Path(project).name != project or project in {".", ".."}:
        raise ValueError("invalid project name")
    project_root = _under(root, root / project)
    removed = []
    for folder in (project_root / "logs" / str(job["id"]), project_root / "work" / str(job["id"])):
        folder = _under(root, folder)
        if folder.is_dir():
            shutil.rmtree(folder)
            removed.append(str(folder))
    repo = _under(root, project_root / "repo")
    if repo.is_dir() and (repo / ".git").exists():
        default_branch = job.get("default_branch")
        if not default_branch:
            return removed
        git = ["git", "-c", f"safe.directory={repo}", "-C", str(repo)]
        try:
            names_proc = subprocess.run([*git, "branch", "--list", f"job/{job['id']}-*"],
                                        capture_output=True, text=True)
            if names_proc.returncode != 0:
                log.warning("could not list cleanup branches in %s: %s", repo, names_proc.stderr.strip())
                return removed
            names = names_proc.stdout.splitlines()
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("could not inspect cleanup branches in %s: %s", repo, exc)
            return removed
        for raw in names:
            branch = raw.strip().lstrip("* ")
            if not branch.startswith(f"job/{job['id']}-"):
                continue
            try:
                merged = subprocess.run([*git, "merge-base", "--is-ancestor", branch,
                                         default_branch], capture_output=True)
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("could not check cleanup branch %s in %s: %s", branch, repo, exc)
                continue
            if merged.returncode == 0:
                try:
                    proc = subprocess.run([*git, "branch", "-d", branch], capture_output=True, text=True)
                except (OSError, subprocess.SubprocessError) as exc:
                    log.warning("could not remove cleanup branch %s in %s: %s", branch, repo, exc)
                    continue
                if proc.returncode == 0:
                    removed.append(f"{repo}: {branch}")
                else:
                    log.warning("could not remove cleanup branch %s in %s: %s", branch, repo,
                                proc.stderr.strip())
    return removed
