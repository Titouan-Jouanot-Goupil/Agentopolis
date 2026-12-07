"""Nightly database backups: pg_dump runs inside the db container (its client
matches the server), its output streams into /srv/city/backups, and only the
newest 14 dumps are kept.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

BACKUPS = Path(os.environ.get("CITY_BACKUPS", "/srv/city/backups"))
KEEP = 14
PREFIX = "city-"
SUFFIX = ".dump"


async def backup(docker, records, project: str = "city", keep: int = KEEP, log=print) -> Path | None:
    """One custom-format dump (pg_restore reads it). Returns its path, or None."""
    containers = await docker.service_containers(project, "db")
    if not containers:
        await records.backup_record("", 0, False, "the db container is not running")
        log("backup: the db container is not running")
        return None
    BACKUPS.mkdir(parents=True, exist_ok=True)
    name = f"{PREFIX}{datetime.now(UTC):%Y%m%d-%H%M%S}{SUFFIX}"
    tmp = BACKUPS / f".{name}.part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "wb") as f:
            code, _, err = await docker.exec_run(
                containers[0]["Id"], ["pg_dump", "-U", "city", "-d", "city", "-Fc", "--no-password"], sink=f.write)
        size = tmp.stat().st_size
        with tmp.open("rb") as f:
            magic = f.read(5)
        if code != 0 or magic != b"PGDMP":
            raise RuntimeError(f"pg_dump exit {code}: {err.strip()[-500:] or 'not a dump'}")
        path = BACKUPS / name
        tmp.rename(path)
    except Exception as exc:  # noqa: BLE001 - recorded, the run goes on
        tmp.unlink(missing_ok=True)
        await records.backup_record("", 0, False, str(exc))
        log(f"backup failed: {exc}")
        return None
    await records.backup_record(name, size, True)
    log(f"backup: {name} ({size / 1e6:.1f} MB)")
    for old in prune(keep):
        log(f"backup: removed {old}")
    return path


def prune(keep: int = KEEP) -> list[str]:
    dumps = sorted(p for p in BACKUPS.glob(f"{PREFIX}*{SUFFIX}") if p.is_file() and not p.is_symlink())
    removed = []
    for p in dumps[:-keep] if keep > 0 else []:
        p.unlink()
        removed.append(p.name)
    return removed
