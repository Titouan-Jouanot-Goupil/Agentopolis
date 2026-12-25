"""Putting a backup back: what it holds, what it would replace, what only the admin can do again.

The standard library only. Two callers share it: `ops/restore.py` (the admin, on the VM) and the
tester's weekly restore test (a throwaway root and stack). It never returns or prints a value of a
setting: the backup holds `(hidden)` for every secret-like key, and only the key names are reported.
"""

from __future__ import annotations

import io
import os
import re
import tarfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from city.dispatcher.settings_watch import HIDDEN
from city.security import backup

MAX_MEMBER = 1_000_000
WORKER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.toml$")
# member of the files archive -> path under the city root
FIXED = {member: relative for relative, member in backup.FILES}
REQUIRED = ("settings.toml", "planner-notes/CLAUDE.md")


class RestoreError(Exception):
    pass


@dataclass
class Backup:
    dump: Path
    archive: Path | None
    members: dict[str, bytes] = field(default_factory=dict)


@dataclass
class Item:
    member: str
    dest: str                   # relative to the city root
    status: str                 # new | same | replaces
    hidden: list[str] = field(default_factory=list)


def find(arg: str | None, folder: Path | None = None) -> Path:
    """A dump by path, by its stamp (20261210-030000) or the newest one (None or 'latest')."""
    folder = folder or backup.BACKUPS
    if arg in (None, "", "latest"):
        dumps = sorted(p for p in folder.glob(f"{backup.PREFIX}*{backup.SUFFIX}") if p.is_file() and not p.is_symlink())
        if not dumps:
            raise RestoreError(f"no dump in {folder}")
        return dumps[-1]
    path = Path(arg)
    if not path.exists() and "/" not in arg:
        path = folder / (arg if arg.endswith(backup.SUFFIX) else f"{backup.PREFIX}{arg}{backup.SUFFIX}")
    if path.is_symlink() or not path.is_file():
        raise RestoreError(f"not a backup dump: {path.name}")
    return path


def load(dump: Path) -> Backup:
    """Check the dump's header and read the files archive next to it (members are small and named)."""
    with dump.open("rb") as f:
        if f.read(5) != backup.DUMP_MAGIC:
            raise RestoreError(f"{dump.name} is not a pg_dump custom-format file")
    archive = dump.with_name(dump.name.removesuffix(backup.SUFFIX) + ".files.tar.gz")
    result = Backup(dump, None)
    if archive.is_symlink() or not archive.is_file():
        return result
    result.archive = archive
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for info in tar.getmembers():
                if not info.isreg() or info.size > MAX_MEMBER or _dest(info.name) is None:
                    continue
                result.members[info.name] = tar.extractfile(info).read()
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise RestoreError(f"{archive.name} cannot be read: {exc.__class__.__name__}") from None
    return result


def _dest(member: str) -> str | None:
    if member in FIXED:
        return FIXED[member]
    folder, _, name = member.partition("/")
    if folder == "workers" and WORKER_NAME.match(name):
        return member
    return None


def hidden_keys(text: str) -> list[str]:
    """Names of the keys whose value the backup replaced by (hidden)."""
    keys = []
    for line in text.splitlines():
        m = backup._TOML_ASSIGNMENT.match(line)
        if m and line.split("=", 1)[1].strip().strip("\"'") == HIDDEN:
            keys.append(m.group(2).strip("\"'"))
    return keys


def _read(path: Path) -> bytes | None:
    try:
        return None if path.is_symlink() else path.read_bytes()
    except OSError:
        return None


def plan(b: Backup, root: Path) -> tuple[list[Item], list[str]]:
    """What each file would do at the root, and what the backup lacks."""
    items = []
    for member in sorted(b.members):
        dest = _dest(member)
        current = _read(root / dest)
        status = "new" if current is None else "same" if current == b.members[member] else "replaces"
        items.append(Item(member, dest, status, hidden_keys(b.members[member].decode("utf-8", "replace"))))
    missing = [m for m in REQUIRED if m not in b.members]
    if b.archive is None:
        missing.insert(0, "the files archive (" + b.dump.name.removesuffix(backup.SUFFIX) + ".files.tar.gz)")
    if not any(m.startswith("workers/") for m in b.members):
        missing.append("worker files")
    return items, missing


def holds_city(root: Path, app: Path | None = None) -> list[str]:
    """Why this root is not empty: files an admin made, apart from what make-secrets.sh creates."""
    reasons = []
    example = _read(app / "settings.example.toml") if app else None
    settings = _read(root / "settings.toml")
    if settings is not None and settings != example:
        reasons.append("settings.toml differs from the example")
    stock = {p.name: _read(p) for p in (app / "ops" / "workers").glob("*.toml")} if app else {}
    custom = [p.name for p in sorted((root / "workers").glob("*.toml")) if _read(p) != stock.get(p.name)]
    if custom:
        reasons.append(f"{len(custom)} worker file(s) made or changed by an admin")
    if (root / "projects" / "CLAUDE.md").is_file():
        reasons.append("the planner's notes exist")
    return reasons


def _write(path: Path, data: bytes, mode: int) -> None:
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise RestoreError(f"refusing to write through a link: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.restore")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(part, mode)
    part.replace(path)


def put_files(b: Backup, root: Path, safety: Path | None = None) -> list[str]:
    """Write the backup's files under the root. What they replace is first copied, as it is, to `safety`."""
    done = []
    for member in sorted(b.members):
        dest = _dest(member)
        target = root / dest
        if dest == "app/TESTS_METIERS.md" and not (root / "app").is_dir():
            continue                    # no code folder here: nothing to put the admin's rules into
        current = _read(target)
        if current == b.members[member]:
            continue
        if current is not None and safety is not None:
            safety.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write(safety / dest.replace("/", "__"), current, 0o640)
        _write(target, b.members[member], 0o660)
        done.append(dest)
    return done


def worker_logins(b: Backup) -> list[tuple[str, str]]:
    out = []
    for member in sorted(b.members):
        if member.startswith("workers/"):
            adapter = ""
            try:
                adapter = str(tomllib.loads(b.members[member].decode("utf-8")).get("adapter", ""))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                pass
            out.append((member.removeprefix("workers/"), adapter))
    return out


def todo(b: Backup) -> list[str]:
    """What only the admin can do again. Key names and file names, never a value."""
    lines = []
    for member in sorted(b.members):
        keys = hidden_keys(b.members[member].decode("utf-8", "replace"))
        if keys:
            lines.append(f"Type the hidden values again in {_dest(member)}: {', '.join(keys)}")
    for name, adapter in worker_logins(b):
        lines.append(f"Log in the worker {name}" + (f" ({adapter})" if adapter else "")
                     + " again on the Workers page: its login is not in a backup")
    lines.append("Log in the planner again (Claude Code asks at its first start: its login is not in a backup)")
    lines.append("Save the git credentials again (Settings) and put back secrets/city_push_key if the planner pushes"
                 " the city's repo: neither is in a backup")
    return lines


def safe_tail(out: str, n: int = 6) -> str:
    """The last error lines of a tool, without the CONTEXT lines pg_restore fills with row data."""
    lines = [ln[:240] for ln in out.splitlines() if ln.strip() and not ln.lstrip().startswith(("CONTEXT", "DETAIL"))]
    return "\n".join(lines[-n:])


def report(b: Backup, root: Path) -> str:
    items, missing = plan(b, root)
    out = io.StringIO()
    print(f"Database dump: {b.dump.name} ({b.dump.stat().st_size / 1e6:.1f} MB)", file=out)
    print("Files:", file=out)
    for it in items:
        extra = f" (hidden values: {', '.join(it.hidden)})" if it.hidden else ""
        print(f"  {it.status:9} {it.dest}{extra}", file=out)
    if not items:
        print("  none", file=out)
    print("Missing from the backup: " + (", ".join(missing) if missing else "nothing"), file=out)
    return out.getvalue()
