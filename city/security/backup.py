"""Nightly database backups: pg_dump runs inside the db container (its client
matches the server), its output streams into /srv/city/backups, and only the
daily, weekly and monthly dumps are kept.
"""

from __future__ import annotations

import io
import os
import re
import tarfile
from datetime import UTC, datetime
from pathlib import Path

from city.dispatcher.settings_watch import HIDDEN, secret_key

BACKUPS = Path(os.environ.get("CITY_BACKUPS", "/srv/city/backups"))
KEEP_DAILY = 3
KEEP_WEEKLY = 2
KEEP_MONTHLY = 1
PREFIX = "city-"
SUFFIX = ".dump"
DUMP_MAGIC = b"PGDMP"
FILES = (
    ("settings.toml", "settings.toml"),
    ("projects/CLAUDE.md", "planner-notes/CLAUDE.md"),
    ("app/TESTS_METIERS.md", "TESTS_METIERS.md"),
)

_TOML_ASSIGNMENT = re.compile(r"^(\s*)(\"(?:[^\"\\]|\\.)*\"|'[^']*'|[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\s*=")


def mask_secrets(text: str) -> str:
    """Hide secret-like TOML assignments while preserving all other lines."""
    masked = []
    for line in text.splitlines(keepends=True):
        match = _TOML_ASSIGNMENT.match(line)
        if match and secret_key(match.group(2).strip("\"'")):
            ending = "\n" if line.endswith("\n") else ""
            masked.append(f'{match.group(1)}{match.group(2)} = "{HIDDEN}"{ending}')
        else:
            masked.append(line)
    return "".join(masked)


def files_archive(stamp: str) -> Path | None:
    """Archive the explicitly approved city files, masking TOML secrets."""
    root = Path(os.environ.get("CITY_ROOT", "/srv/city"))
    sources: list[tuple[Path, str, bool]] = []

    def safe_file(source: Path) -> bool:
        if source.is_symlink() or not source.is_file():
            return False
        return all(not parent.is_symlink() for parent in source.parents if parent != root.parent)

    for relative, member in FILES:
        source = root / relative
        if safe_file(source):
            sources.append((source, member, source.suffix == ".toml"))
    workers = root / "workers"
    if workers.is_dir() and not workers.is_symlink():
        for source in sorted(workers.glob("*.toml")):
            if safe_file(source):
                sources.append((source, f"workers/{source.name}", True))
    if not sources:
        return None

    BACKUPS.mkdir(parents=True, exist_ok=True)
    name = f"{PREFIX}{stamp}.files.tar.gz"
    path = BACKUPS / name
    part = BACKUPS / f".{name}.part"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                for source, member, mask in sources:
                    # Recheck the final path immediately before opening it.
                    if not safe_file(source):
                        continue
                    data = source.read_bytes()
                    if mask:
                        data = mask_secrets(data.decode("utf-8")).encode("utf-8")
                    info = tarfile.TarInfo(member)
                    info.size = len(data)
                    info.mode = 0o640
                    info.type = tarfile.REGTYPE
                    archive.addfile(info, io.BytesIO(data))
        part.chmod(0o640)
        part.rename(path)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    return path


async def backup(docker, records, project: str = "city", daily: int = KEEP_DAILY,
                 weekly: int = KEEP_WEEKLY, monthly: int = KEEP_MONTHLY, log=print) -> Path | None:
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
        if code != 0 or magic != DUMP_MAGIC:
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
    try:
        files_archive(name.removeprefix(PREFIX).removesuffix(SUFFIX))        # the same stamp as its dump
    except Exception as exc:  # noqa: BLE001 - a files archive must not invalidate the dump
        log(f"backup files archive failed: {exc}")
    for old in prune(daily, weekly, monthly):
        log(f"backup: removed {old}")
    return path


def _dump_time(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.name, f"{PREFIX}%Y%m%d-%H%M%S{SUFFIX}").replace(tzinfo=UTC)
    except ValueError:
        return None


def prune(daily: int = KEEP_DAILY, weekly: int = KEEP_WEEKLY, monthly: int = KEEP_MONTHLY,
          now: datetime | None = None) -> list[str]:
    """Keep the newest dump for each selected day, ISO week and calendar month."""
    dumps = [(p, _dump_time(p)) for p in sorted(BACKUPS.glob(f"{PREFIX}*{SUFFIX}"))
             if p.is_file() and not p.is_symlink()]
    parsed = sorted(((p, stamp) for p, stamp in dumps if stamp is not None), key=lambda row: row[1])
    keep: set[Path] = set()

    days: dict[tuple[int, int, int], list[tuple[Path, datetime]]] = {}
    for row in parsed:
        days.setdefault((row[1].year, row[1].month, row[1].day), []).append(row)
    for rows in list(days.values())[-max(0, int(daily)) :] if int(daily) > 0 else ():
        keep.add(rows[-1][0])

    weeks: dict[tuple[int, int], list[tuple[Path, datetime]]] = {}
    months: dict[tuple[int, int], list[tuple[Path, datetime]]] = {}
    for row in parsed:
        stamp = row[1]
        weeks.setdefault(stamp.isocalendar()[:2], []).append(row)
        months.setdefault((stamp.year, stamp.month), []).append(row)
    for groups, count in ((weeks, weekly), (months, monthly)):
        eligible = [(key, rows) for key, rows in groups.items() if not any(row[0] in keep for row in rows)]
        selected = sorted(eligible, key=lambda group: group[1][-1][1])[-int(count) :] if int(count) > 0 else ()
        for _, rows in selected:
            keep.add(rows[-1][0])

    # The latest valid dump must survive even when all rotation counts are zero.
    if parsed:
        keep.add(parsed[-1][0])
    removed = []
    for p, stamp in dumps:
        if stamp is not None and p not in keep:
            p.unlink()
            (BACKUPS / f"{p.stem}.files.tar.gz").unlink(missing_ok=True)
            removed.append(p.name)
    dump_names = {p.name for p, _ in dumps if p.exists()}
    for archive in BACKUPS.glob(f"{PREFIX}*.files.tar.gz"):
        matching_dump = archive.name.removesuffix(".files.tar.gz") + SUFFIX
        if matching_dump not in dump_names:
            archive.unlink(missing_ok=True)
    return removed
