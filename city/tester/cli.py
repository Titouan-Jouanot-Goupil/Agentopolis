"""city-tester: the tester service and its commands.

  city-tester run                        the service (the tester container's command)
  city-tester health|website|passive|attack|restore|review
                                         run that test now (queued for the running service) and follow it
  city-tester drills [--only NAME]...    the crash drills (all, or the named ones), followed
  city-tester findings [--all]           open findings (--all: resolved ones too)
  city-tester pause | resume             stop every test at once / let them run again
  city-tester drills-on                  turn the drills back on after a failed recovery
  city-tester probe URL                  (internal) the attack scan's own tests, in the throwaway copy
  city-tester health-check               exit 0 if the service's loop is alive

Drills: kill-job, kill-dispatcher, restart-db, memory, quota, offline, github, disk.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import time

TESTS = ("health", "website", "passive", "attack", "restore", "review", "layout")


def _settings():
    from city.config import load_settings

    return load_settings()


async def _open():
    from city.cli import open_records
    from city.dispatcher.docker import Docker

    records, close = await open_records(_settings())
    return records, close, Docker(os.environ.get("CITY_DOCKER_SOCKET", "/var/run/docker.sock"))


async def follow(records, kind: str, options: dict) -> int:
    """Queue a test for the service and print its log until it ends."""
    tid = await records.stask_create(kind, "cli", options)
    if tid is None:
        print(f"a {kind} test is already waiting or running: following it")
        tid = next(t["id"] for t in await records.stasks_open() if t["kind"] == kind)
    last = (await records.test_runs(1) or [{"id": 0}])[0]["id"]
    printed: dict[int, int] = {}

    def ours(run: dict) -> bool:
        """A run of this test (a drill run is one test run per drill)."""
        return run["id"] > last and (run["kind"] == kind or (kind == "drills" and run["kind"].startswith("drill:")))

    while True:
        for run in sorted(await records.test_runs(20), key=lambda r: r["id"]):
            if not ours(run):
                continue
            full = await records.test_run(run["id"])
            lines = (full or {}).get("log", "").splitlines()
            for line in lines[printed.get(run["id"], 0):]:
                print(f"[{run['kind']}] {line}", flush=True)
            printed[run["id"]] = len(lines)
        task = next((t for t in await records.stasks_recent(50) if t["id"] == tid), None)
        if task and task["status"] in ("done", "failed", "cancelled"):
            runs = [r for r in await records.test_runs(30) if ours(r)]
            for r in sorted(runs, key=lambda r: r["id"]):
                print(f"{r['kind']}: {r['result']}")
            return 0 if task["status"] == "done" else 1
        await asyncio.sleep(2)


async def show_findings(records, include_resolved: bool) -> int:
    rows = await records.findings_list("open", 500)
    if include_resolved:
        rows += await records.findings_list("resolved", 200)
    for f in rows:
        print(f"{f['status']:8} {f['severity']:8} {f['source']:8} {f['title']}")
        if f["detail"]:
            print(f"{'':27}{f['detail'][:300]}")
    if not rows:
        print("no open findings")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="city-tester", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    for name in TESTS:
        sub.add_parser(name)
    p = sub.add_parser("drills")
    p.add_argument("--only", action="append", default=[], help="only this drill (repeatable)")
    p = sub.add_parser("findings")
    p.add_argument("--all", action="store_true")
    for name in ("pause", "resume", "drills-on", "health-check"):
        sub.add_parser(name)
    p = sub.add_parser("probe")
    p.add_argument("url")
    args = parser.parse_args(argv)

    if args.command == "probe":
        from city.tester.probe import main as probe

        return probe([args.url])
    if args.command == "health-check":
        from city.tester.service import heartbeat_age

        age = heartbeat_age()
        print("no heartbeat yet" if age is None else f"heartbeat {age:.0f} s ago")
        return 0 if age is not None and age < 90 else 1

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)     # the website checks make hundreds of requests
    os.umask(0o002)

    async def run() -> int:
        from city.tester.run import DRILLS_OFF_KEY, PAUSED_KEY

        records, close, docker = await _open()
        try:
            if args.command == "run":
                from city.tester.service import TesterService

                service = asyncio.create_task(TesterService(_settings(), records, docker).run_forever())
                stop = asyncio.Event()
                loop = asyncio.get_running_loop()
                for sig in (signal.SIGTERM, signal.SIGINT):
                    loop.add_signal_handler(sig, stop.set)
                await asyncio.wait([service, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
                if service.done():
                    service.result()
                service.cancel()
                return 0
            if args.command == "findings":
                return await show_findings(records, args.all)
            if args.command == "pause":
                await records.state_set(PAUSED_KEY, {"by": "cli"})
                print("tests paused: the running one stops now")
                return 0
            if args.command == "resume":
                print("tests resumed" if await records.state_delete(PAUSED_KEY) else "tests were not paused")
                return 0
            if args.command == "drills-on":
                print("drills on again" if await records.state_delete(DRILLS_OFF_KEY) else "drills were on")
                return 0
            options = {"only": args.only} if args.command == "drills" else {}
            return await follow(records, args.command, options)
        finally:
            await docker.close()
            await close()

    started = time.monotonic()
    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        print(f"stopped following after {time.monotonic() - started:.0f} s (the test goes on)", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
