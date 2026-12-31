#!/usr/bin/env python3
"""Start the city again after a full stop (a systemd user timer of the city user).

The website's Full stop box asks the security service to write the wake time to
/srv/city/wake/wake-at and stop every container. This script runs every 5 minutes
(city-wake.timer, no root): it touches /srv/city/wake/timer-ok so the website knows
the timer runs, and once the wake time has come it runs `docker compose up -d` in
/srv/city/app, a normal start. The security service removes the wake file when it
is up again, so a start that fails is tried again at the next run.

    python3 /srv/city/app/ops/wake.py          what the timer runs
    python3 /srv/city/app/ops/wake.py --now    wake the city now, whatever the wake time
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(os.environ.get("CITY_ROOT", "/srv/city"))
WAKE = ROOT / "wake"
APP = ROOT / "app"
DOCKER = shlex.split(os.environ.get("CITY_DOCKER", "docker"))   # tests replace it


def wake_time(path: Path) -> datetime | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def log(line: str) -> None:
    try:
        with (WAKE / "wake.log").open("a") as handle:
            handle.write(f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}\n")
    except OSError:
        pass
    print(line)


def main(argv: list[str]) -> int:
    now_flag = "--now" in argv
    WAKE.mkdir(parents=True, exist_ok=True)
    try:
        (WAKE / "timer-ok").write_text(datetime.now(UTC).isoformat() + "\n")
    except OSError as exc:
        print(f"cannot write the heartbeat: {exc}", file=sys.stderr)
    when = wake_time(WAKE / "wake-at")
    if not now_flag and (when is None or datetime.now(UTC) < when):
        return 0
    log(f"waking the city ({'asked now' if now_flag else f'wake time {when.isoformat()}'})")
    result = subprocess.run([*DOCKER, "compose", "up", "-d"], cwd=APP, capture_output=True, text=True,
                            timeout=1800)
    log(f"docker compose up -d exited {result.returncode}: {(result.stdout + result.stderr).strip()[-500:]}")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
