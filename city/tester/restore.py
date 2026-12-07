"""The weekly backup restore test: the newest good dump goes into a throwaway
database (city-db, no network, its data on tmpfs), and the result is compared
with the live database: the same tables, the same migrations, and rows where
the live database has them."""

from __future__ import annotations

import asyncio
import secrets
import time

from city.security import backup as backups
from city.security.compose import run as run_cmd
from city.tester.run import TestRun

NAME = "city-restore-test"
IMAGE = "city-db:latest"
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


async def psql(sql: str, timeout: float = 60) -> tuple[int, str]:
    return await run_cmd(["docker", "exec", NAME, "psql", "-U", "city", "-d", "city", "-At", "-F", "\t",
                          "-c", sql], timeout=timeout, keep=None)


async def wait_ready(timeout: float = 90) -> bool:
    """The image's entrypoint starts a temporary server first: wait for the real one."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code, out = await run_cmd(["docker", "logs", NAME], timeout=20, keep=200)
        if "PostgreSQL init process complete" in out:
            code, _ = await psql("SELECT 1", timeout=10)
            if code == 0:
                return True
        await asyncio.sleep(2)
    return False


async def restore(svc, run: TestRun) -> None:
    dump = newest_dump()
    if dump is None:
        run.find("restore:no-dump", "high", "No database dump to restore", str(backups.BACKUPS))
        return
    run.log(f"restoring {dump.name} ({dump.stat().st_size / 1e6:.1f} MB) into a throwaway database")
    run.summary["dump"] = dump.name
    await run_cmd(["docker", "rm", "-f", NAME], timeout=60)
    code, out = await run_cmd([
        "docker", "run", "-d", "--name", NAME, "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "256", "--memory", "512m", "--memory-swap", "512m",
        "--shm-size", "64m", "--user", "999:0", "--label", "city.managed=true", "--label", "city.role=restore-test",
        "--tmpfs", "/tmp", "--tmpfs", "/var/run/postgresql:mode=1777",
        "--tmpfs", "/var/lib/postgresql:uid=999,gid=0,mode=0700",
        "-e", "POSTGRES_DB=city", "-e", "POSTGRES_USER=city", "-e", f"POSTGRES_PASSWORD={secrets.token_urlsafe(24)}",
        "--pull", "never", IMAGE], timeout=120)
    try:
        if code != 0:
            raise RuntimeError("the throwaway database did not start: " + out[-300:])
        if not await wait_ready():
            raise RuntimeError("the throwaway database did not become ready")
        started = time.monotonic()
        code, out = await run_cmd(["docker", "exec", "-i", NAME, "pg_restore", "-U", "city", "-d", "city",
                                   "--no-owner", "--exit-on-error"], timeout=1800, stdin=dump.read_bytes())
        run.summary["restore_s"] = round(time.monotonic() - started, 1)
        if code != 0:
            run.find("restore:failed", "critical", f"The dump {dump.name} does not restore", out[-1500:])
            return
        run.log(f"restored in {run.summary['restore_s']} s")
        code, out = await psql(COUNTS_SQL, timeout=300)
        if code != 0:
            raise RuntimeError("could not count the restored rows: " + out[-300:])
        restored = {}
        for line in out.splitlines():
            name, _, n = line.partition("\t")
            if n.strip().lstrip("-").isdigit():
                restored[name] = int(n)
        live = await svc.records.table_counts()
        compare(run, restored, live)
    finally:
        await run_cmd(["docker", "rm", "-f", NAME], timeout=120)
        run.log("throwaway database removed")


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
