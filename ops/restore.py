#!/usr/bin/env python3
"""Put the city back from a backup (run by the admin as the city user, never as root).

    python3 ops/restore.py --check BACKUP     say what would be put back and what is missing; changes nothing
    python3 ops/restore.py BACKUP             restore on an empty /srv/city
    python3 ops/restore.py --replace-city BACKUP   restore over a city that holds data (it is backed up first)

BACKUP is a dump in /srv/city/backups: its path, its stamp (20261210-030000) or `latest`.

Steps: stop the services that write; ops/make-secrets.sh (secrets, folders); start the database;
pg_restore; the settings, worker files and planner's notes from the files archive; `docker compose
up -d`. It ends with what only the admin can do again (the backup holds `(hidden)` for every
secret, and no login). It prints file names and key names, never a value.
The shared code is city/security/restore.py; the weekly restore test runs the same on a throwaway stack.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

from city.security import restore as core  # noqa: E402

WRITERS = ("web", "dispatcher", "security", "tester", "planner")
DATA_TABLES = ("admins", "projects", "workers", "jobs")


def run(cmd, *, stdin=None, stdout=None, cwd=APP, check=True):
    """Run a command; its output is captured unless `stdout` is a file. Returns (code, text)."""
    p = subprocess.run(cmd, cwd=cwd, stdin=stdin, stdout=stdout or subprocess.PIPE, stderr=subprocess.STDOUT)
    text = (p.stdout or b"").decode("utf-8", "replace")
    if check and p.returncode != 0:
        raise core.RestoreError(f"{' '.join(cmd[:4])} failed (exit {p.returncode}):\n{core.safe_tail(text)}")
    return p.returncode, text


def compose(*args, **kw):
    return run(["docker", "compose", *args], **kw)


def db_rows(root: Path) -> dict[str, int] | None:
    """Row counts of the live database, or None when it cannot be asked (no secrets yet, or not running)."""
    if not (root / "secrets" / "db_password").is_file():
        return None
    code, out = compose("ps", "--status", "running", "-q", "db", check=False)
    if code != 0 or not out.strip():
        return None
    counts = {}
    for table in DATA_TABLES:
        code, out = compose("exec", "-T", "db", "psql", "-U", "city", "-d", "city", "-At", "-c",
                            f"SELECT count(*) FROM {table}", check=False)
        if code == 0 and out.strip().isdigit():
            counts[table] = int(out.strip())
    return counts or None


def holds(root: Path, rows: dict[str, int] | None) -> list[str]:
    reasons = core.holds_city(root, APP)
    if rows and any(rows.values()):
        reasons.append("the database holds " + ", ".join(f"{n} {t}" for t, n in rows.items() if n))
    return reasons


def check(b: core.Backup, root: Path) -> int:
    print(core.report(b, root), end="")
    rows = db_rows(root)
    reasons = holds(root, rows)
    print("This city holds data: " + "; ".join(reasons) + "\n  A restore needs --replace-city." if reasons
          else "The target looks empty: a restore needs no --replace-city.")
    if rows is None:
        print("The live database was not asked (it is not running here).")
    _, missing = core.plan(b, root)
    return 1 if missing else 0


def restore(b: core.Backup, root: Path, replace: bool, start: bool) -> int:
    rows = db_rows(root)
    reasons = holds(root, rows)
    if reasons and not replace:
        print("Refused: this city holds data: " + "; ".join(reasons), file=sys.stderr)
        print("Run again with --replace-city to back it up and replace it.", file=sys.stderr)
        return 2
    stamp = f"{datetime.now(UTC):%Y%m%d-%H%M%S}"
    safety = root / "backups" / f"before-restore-{stamp}"
    print("1. stopping the services that write")
    compose("stop", *WRITERS)
    if reasons:
        print(f"2. backing up the city as it is, to {safety}")
        safety.mkdir(parents=True, exist_ok=True, mode=0o700)
        if rows and any(rows.values()):
            with (safety / "database.dump").open("wb") as f:
                compose("exec", "-T", "db", "pg_dump", "-U", "city", "-d", "city", "-Fc", "--no-password", stdout=f)
            os.chmod(safety / "database.dump", 0o640)
        else:
            print("   (the database is empty or was not running: no dump)")
    else:
        print("2. nothing to back up: the city is empty")
        safety = None
    print("3. secrets and folders (ops/make-secrets.sh)")
    run(["sh", str(APP / "ops" / "make-secrets.sh")])
    print("4. starting the database and restoring the dump")
    compose("up", "-d", "--wait", "db")
    with b.dump.open("rb") as f:
        compose("exec", "-T", "db", "pg_restore", "-U", "city", "-d", "city", "--clean", "--if-exists",
                "--no-owner", "--exit-on-error", stdin=f)
    print("5. putting the files back")
    done = core.put_files(b, root, safety if reasons else None)
    for dest in done:
        print(f"   {dest}")
    if not done:
        print("   (they were already there)")
    if start:
        print("6. starting the city")
        compose("up", "-d")
    else:
        print("6. not started (--no-start): run `docker compose up -d`")
    print("\nWhat only you can do now:")
    for line in core.todo(b):
        print(f"  - {line}")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Restore the city from a backup.")
    ap.add_argument("backup", help="dump path, stamp or `latest`")
    ap.add_argument("--check", action="store_true", help="only report; change nothing")
    ap.add_argument("--replace-city", action="store_true", help="allow replacing a city that holds data")
    ap.add_argument("--no-start", action="store_true", help="do not run docker compose up -d at the end")
    ap.add_argument("--root", default=os.environ.get("CITY_ROOT", "/srv/city"), help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    root = Path(args.root)
    try:
        b = core.load(core.find(args.backup))
        if args.check:
            return check(b, root)
        return restore(b, root, args.replace_city, not args.no_start)
    except core.RestoreError as exc:
        print(f"restore: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
