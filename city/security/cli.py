"""city-security: the security service and its commands.

  city-security run                         the service (the security container's command)
  city-security scan [--now]                scan the VM and every image
  city-security patch [--now] [--force] [--image NAME]... [--drill-break IMAGE] [--keep-canary]
  city-security rollback                    put the last patch run's services back on their previous images
  city-security backup [--now]              dump the database to /srv/city/backups
  city-security releases                    new releases of the pinned tools (notify only)
  city-security smoke URL                   smoke tests of a website (used in the throwaway stack)
  city-security health                      exit 0 if the service's loop is alive
  city-security self-update ...             (internal) the helper container that replaces the service

scan, patch, rollback and backup are queued for the running service (one at a
time, the same way the Security page asks), and their progress is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import time


def _settings():
    from city.config import load_settings

    return load_settings()


async def _open():
    from city.cli import open_records
    from city.dispatcher.docker import Docker

    records, close = await open_records(_settings())
    return records, close, Docker(os.environ.get("CITY_DOCKER_SOCKET", "/var/run/docker.sock"))


async def follow_task(records, kind: str, options: dict) -> int:
    """Queue a task for the service and print its progress until it ends."""
    tid = await records.stask_create(kind, "cli", options)
    if tid is None and kind == "patch":        # another one, perhaps for other images: ours comes after it
        print("a patch is already waiting or running: yours starts after it", flush=True)
        while tid is None:
            await asyncio.sleep(5)
            tid = await records.stask_create(kind, "cli", options)
    if tid is None:
        print(f"a {kind} is already waiting or running: following it")
        tid = next(t["id"] for t in await records.stasks_open() if t["kind"] == kind)
    printed = 0
    run_id = None
    while True:
        task = next((t for t in await records.stasks_recent(50) if t["id"] == tid), None)
        if kind in ("patch", "rollback"):
            runs = await records.patch_runs(3)
            began = task.get("started_at") if task else None       # its own run, never an older or a nightly one
            run = next((r for r in reversed(runs) if began and r["started_at"] >= began), None) if run_id is None else \
                await records.patch_run(run_id)
            if run:
                run_id = run["id"]
                lines = run["log"].splitlines()
                for line in lines[printed:]:
                    print(line, flush=True)
                printed = len(lines)
        if task and task["status"] in ("done", "failed", "cancelled"):
            if kind == "scan":
                scan = (await records.scans_recent(1) or [{}])[0]
                print(scan.get("log", ""))
            print(f"{kind}: {task['status']}" + (f" ({task['error']})" if task.get("error") else ""))
            if run_id:
                run = await records.patch_run(run_id)
                print(f"patch run #{run_id}: {run['result']}")
            return 0 if task["status"] == "done" else 1
        await asyncio.sleep(2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="city-security", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    for name in ("scan", "backup"):
        sub.add_parser(name).add_argument("--now", action="store_true", help="(the default: right away)")
    p = sub.add_parser("patch")
    p.add_argument("--now", action="store_true", help="(the default: right away)")
    p.add_argument("--force", action="store_true", help="rebuild even what looks up to date")
    p.add_argument("--image", action="append", default=[], help="only this image or service (repeatable)")
    p.add_argument("--drill-break", metavar="IMAGE", help="drill: break this image's candidate on purpose")
    p.add_argument("--keep-canary", action="store_true", help="leave the throwaway stack up (debugging)")
    sub.add_parser("rollback")
    sub.add_parser("releases")
    p = sub.add_parser("smoke")
    p.add_argument("url")
    sub.add_parser("health")
    p = sub.add_parser("self-update")
    p.add_argument("--project-dir", required=True)
    p.add_argument("--run", required=True)
    args = parser.parse_args(argv)

    if args.command == "smoke":
        from city.security.smoke import main as smoke

        return smoke(args.url)
    if args.command == "health":
        from city.security.service import heartbeat_age

        age = heartbeat_age()
        print("no heartbeat yet" if age is None else f"heartbeat {age:.0f} s ago")
        return 0 if age is not None and age < 90 else 1

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.umask(0o002)        # files under /srv/city stay writable for the city group on the host

    async def run() -> int:
        if args.command == "self-update":
            from city.dispatcher.docker import Docker
            from city.security.patch import self_update_helper

            docker = Docker()
            try:
                return await self_update_helper(docker, args.project_dir, args.run)
            finally:
                await docker.close()
        records, close, docker = await _open()
        try:
            if args.command == "run":
                from city.security.service import SecurityService

                service = asyncio.create_task(SecurityService(_settings(), records, docker).run_forever())
                stop = asyncio.Event()
                loop = asyncio.get_running_loop()
                for sig in (signal.SIGTERM, signal.SIGINT):
                    loop.add_signal_handler(sig, stop.set)
                await asyncio.wait([service, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
                if service.done():
                    service.result()
                service.cancel()
                return 0
            if args.command == "releases":
                from city.security.service import SecurityService

                rows = await SecurityService(_settings(), records, docker).check_releases()
                for r in rows:
                    if r.get("error"):
                        print(f"{r['tool']}: {r['installed']} (check failed: {r['error']})")
                    else:
                        ends = r["cooldown_ends"]
                        state = ("up to date" if not r["newer"] else
                                 f"{r['latest']} is out" + (f", usable from {ends:%Y-%m-%d}" if ends else ""))
                        print(f"{r['tool']}: {r['installed']} ({state})")
                return 0
            options = {}
            if args.command == "patch":
                options = {"force": args.force, "only": args.image, "drill_break": args.drill_break,
                           "keep_canary": args.keep_canary}
            return await follow_task(records, args.command, options)
        finally:
            await docker.close()
            await close()

    started = time.monotonic()
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        print(f"stopped following after {time.monotonic() - started:.0f} s (the task goes on)", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
