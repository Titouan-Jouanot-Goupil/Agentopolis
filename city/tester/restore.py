"""The weekly backup restore test: the newest good dump goes into the throwaway stack
(attack.yaml: city-db and city-app, no network, data on tmpfs) and the result is compared
with the live database: the same tables, the same migrations, and rows where the live
database has them. The backup's files go onto an empty root with the code of ops/restore.py
(city/security/restore.py), and an admin of the backup signs in to the restored website."""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from city.security import backup as backups
from city.security import restore as core
from city.security.compose import Compose
from city.tester import attack
from city.tester.run import WORKDIR, TestRun

PROJECT = "city-restore"
# A query both sides answer: every table of the public schema with its row count.
COUNTS_SQL = ("SELECT table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I',"
              " table_schema, table_name), false, true, '')))[1]::text::bigint AS n"
              " FROM information_schema.tables WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'"
              " ORDER BY 1")
# Rows an admin adds by hand: a day between the dump and the test rarely changes them.
STABLE = ("admins", "projects", "workers", "schema_migrations")


def newest_dump():
    dumps = sorted(p for p in backups.BACKUPS.glob(f"{backups.PREFIX}*{backups.SUFFIX}")
                   if p.is_file() and not p.is_symlink())
    return dumps[-1] if dumps else None


async def restore(svc, run: TestRun) -> None:
    dump = newest_dump()
    if dump is None:
        run.find("restore:no-dump", "high", "No database dump to restore", str(backups.BACKUPS))
        return
    run.log(f"restoring {dump.name} ({dump.stat().st_size / 1e6:.1f} MB) on a throwaway copy of the stack")
    run.summary["dump"] = dump.name
    secrets_dir = attack.write_secrets("restore")
    stack = Compose(Path(secrets_dir), [attack.STACK], project=PROJECT)
    env = {"ATTACK_SECRETS": secrets_dir, "ATTACK_APP": "city-app:latest", "ATTACK_DB": "city-db:latest"}
    try:
        await stack("down", "-v", "--remove-orphans", timeout=120, env=env)
        code, out = await stack("up", "-d", "--wait", "--wait-timeout", "120", "--pull", "never", "db",
                                timeout=240, env=env)
        if code != 0:
            raise RuntimeError("the throwaway database did not start: " + core.safe_tail(out))
        started = time.monotonic()
        code, out = await stack("exec", "-T", "db", "pg_restore", "-U", "city", "-d", "city", "--no-owner",
                                "--exit-on-error", timeout=1800, env=env, stdin=dump.read_bytes())
        run.summary["restore_s"] = round(time.monotonic() - started, 1)
        if code != 0:
            run.find("restore:failed", "critical", f"The dump {dump.name} does not restore", core.safe_tail(out, 12))
            return
        run.log(f"restored in {run.summary['restore_s']} s")
        code, out = await stack("exec", "-T", "db", "psql", "-U", "city", "-d", "city", "-At", "-F", "\t",
                                "-c", COUNTS_SQL, timeout=300, env=env)
        if code != 0:
            raise RuntimeError("could not count the restored rows: " + core.safe_tail(out))
        restored = {}
        for line in out.splitlines():
            name, _, n = line.partition("\t")
            if n.strip().lstrip("-").isdigit():
                restored[name] = int(n)
        compare(run, restored, await svc.records.table_counts())
        check_files(run, dump)
        await sign_in(stack, env, run, restored)
    finally:
        await stack("down", "-v", "--remove-orphans", timeout=180, env=env)
        shutil.rmtree(WORKDIR / "restore-root", ignore_errors=True)
        run.log("throwaway copy removed")


def check_files(run: TestRun, dump) -> None:
    """The files step of ops/restore.py (city/security/restore.py), on an empty throwaway root."""
    root = WORKDIR / "restore-root"
    shutil.rmtree(root, ignore_errors=True)
    try:
        b = core.load(dump)
        items, missing = core.plan(b, root)
        written = core.put_files(b, root)
    except core.RestoreError as exc:
        run.find("restore:files", "high", "The backup's files cannot be put back", str(exc))
        return
    run.summary["files"] = {"restored": len(written), "hidden_values": sum(len(i.hidden) for i in items),
                            "missing": missing}
    absent = [m for m in missing if m != "worker files"]
    if absent:
        run.find("restore:files", "high", "The backup lacks files", ", ".join(absent))
    run.log(f"{len(written)} file(s) put back on an empty root; admin to-do list: {len(core.todo(b))} item(s)")


async def sign_in(stack, env: dict, run: TestRun, restored: dict[str, int]) -> None:
    """Start the web service on the restored database and sign in as an admin of the backup."""
    if not restored.get("admins"):
        return                                   # compare() already found the empty table
    code, out = await stack("exec", "-T", "db", "psql", "-U", "city", "-d", "city", "-At", "-c",
                            "SELECT name FROM admins WHERE role = 'admin' ORDER BY id LIMIT 1", env=env)
    admin = out.strip().splitlines()[0] if code == 0 and out.strip() else ""
    code, out = await stack("up", "-d", "--wait", "--wait-timeout", "180", "--pull", "never", "web",
                            timeout=300, env=env)
    if not admin or code != 0:
        run.find("restore:signin", "critical", "The restored database does not start the website",
                 core.safe_tail(out) or "no admin in the dump")
        return
    # The password is the throwaway's own; the dump keeps only the admin's Argon2 hash.
    code, out = await stack("exec", "-T", "web", "city", "admin", "reset-password", admin, "--generate",
                            timeout=60, env=env)
    m = re.search(r"store it in your password manager\):\s*\n(\S+)", out)
    if code != 0 or not m:
        raise RuntimeError("could not set a password on the throwaway copy")
    code, out = await stack("run", "--rm", "--pull", "never", "-e", f"PROBE_PASSWORD={m.group(1)}",
                            "-e", f"PROBE_ADMIN={admin}", "-e", "PROBE_ONLY=login", "probe", timeout=300, env=env)
    run.summary["signed_in"] = code == 0
    if code != 0:
        run.find("restore:signin", "critical", "An admin of the backup cannot sign in to the restored copy",
                 core.safe_tail(out.replace(m.group(1), "(password)")))
    else:
        run.log("signed in to the restored copy")


def compare(run: TestRun, restored: dict[str, int], live: dict[str, int]) -> None:
    run.summary["tables"] = {"restored": len(restored), "live": len(live)}
    run.summary["rows"] = {t: [restored.get(t), live.get(t)] for t in sorted(set(restored) | set(live))}
    missing = sorted(set(live) - set(restored))
    newer = (live.get("schema_migrations") or 0) - (restored.get("schema_migrations") or 0)
    if missing and newer > 0:
        # a migration ran after the dump: its new tables are not in it yet
        run.log(f"the dump predates {newer} migration(s): {', '.join(missing[:20])} not in it yet (expected)")
        run.summary["newer_migrations"] = newer
    elif missing:
        run.find("restore:tables", "high", f"{len(missing)} table(s) missing from the restored dump",
                 ", ".join(missing[:20]))
    empty = [t for t in live if live[t] and restored.get(t) == 0 and t in STABLE]
    if empty:
        run.find("restore:empty", "high", f"Restored tables are empty: {', '.join(empty)}",
                 "The live database has rows in them.")
    drift = [t for t in STABLE if t in restored and t in live and restored[t] != live[t] and t not in empty
             and t != "schema_migrations"]
    if drift:
        run.find("restore:drift", "low", f"Rows changed since the dump in {', '.join(drift)}",
                 "; ".join(f"{t}: {restored[t]} in the dump, {live[t]} now" for t in drift))
    run.log(f"{len(restored)} tables restored, {sum(restored.values())} rows")
