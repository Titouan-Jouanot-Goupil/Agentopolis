"""The drill adapter: the tester's crash drills, with no model.

A drill job's goal holds its settings, one per line:

    steps: 3            DRILL-1.md .. DRILL-3.md, one commit each
    step_seconds: 5     how long each step takes
    fault: quota        once per job, after the first step: quota | memory
    check_network: yes  before each step, check the network is still there (the tester cuts it)

A step already committed (by an earlier run of the job) is skipped, so a run
that picks the job up after a kill, a quota stop or a handoff finishes it from
there. A fault leaves a committed marker first (.drill-fault-<kind>), so it
fires once: the next run finishes normally.

Faults:
- quota: a fake quota error (resets in 2 minutes): the worker sleeps, the job
  moves to another worker.
- memory: allocates past the container's memory cap: the kernel stops the
  container, and only it (exit 137, OOMKilled).
- check_network: when the network interface is gone (the tester cut this
  container's network), the run stops: outcome "unreachable", and the job goes
  back to ready for a worker that still has its network.
"""

from __future__ import annotations

import os
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from city.adapters import common
from city.adapters.common import progress

DEFAULT_MODEL = "none"
MAX_STEPS = 20
PING_URL = os.environ.get("CITY_DRILL_PING", "")    # empty: look for a network interface instead
NET_DIR = os.environ.get("CITY_DRILL_NET_DIR", "/sys/class/net")
PING_TIMEOUT = 10
QUOTA_RESET = timedelta(minutes=2)
_SETTING = re.compile(r"^\s*([a-z_]+)\s*:\s*(\S+)\s*$", re.M)


def settings(goal: str) -> dict:
    found = dict(_SETTING.findall(goal or ""))
    steps = int(found["steps"]) if found.get("steps", "").isdigit() else 3
    secs = float(found["step_seconds"]) if re.fullmatch(r"\d+(\.\d+)?", found.get("step_seconds", "")) else 5.0
    fault = found.get("fault", "none")
    return {"steps": max(1, min(steps, MAX_STEPS)), "step_seconds": min(secs, 600.0),
            "fault": fault if fault in ("quota", "memory") else "none",
            "check_network": found.get("check_network", "no").lower() in ("yes", "true", "1")}


def reachable() -> str | None:
    """None while the container still has its network, else why not. The tester cuts the
    network by disconnecting the container, which removes its interface (only lo is left)."""
    if not PING_URL:
        try:
            nics = [n for n in os.listdir(NET_DIR) if n != "lo"]
        except OSError as exc:
            return f"cannot list {NET_DIR}: {exc}"
        return None if nics else "no network interface left (only lo)"
    try:
        with urllib.request.urlopen(PING_URL, timeout=PING_TIMEOUT) as r:
            r.read(200)
        return None
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        return f"cannot reach {PING_URL}: {reason}"


def commit(paths: list[str], message: str) -> None:
    common.git("add", "--", *paths)
    common.git("commit", "-q", "-m", message)


def wait(seconds: float, watch) -> None:
    """Sleep a step's time, looking at the stop file and the budget. A stop
    request waits for this step's commit; the budget running out ends the wait."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(min(1.0, max(0.0, end - time.monotonic())))
        if watch is not None:
            watch.tick()
            if watch.stop_reason:
                return


def stopping(watch) -> bool:
    if watch is None:
        return False
    watch.tick()
    return bool(watch.stop_reason)


def fault(kind: str, lines: list[str]) -> dict | None:
    marker = f".drill-fault-{kind}"
    if (common.WORK / marker).exists():
        return None                           # this job's fault has fired already
    (common.WORK / marker).write_text(f"fault {kind} fired at {common.now()}\n")
    commit([marker], f"drill: fault {kind}")
    progress(f"fault: {kind}")
    if kind == "quota":
        at = (datetime.now(UTC) + QUOTA_RESET).replace(microsecond=0)
        lines.append(f"Rate limit reached for this drill: try again at {at.isoformat()}")
        return {"quota": True, "resets_at": at.isoformat(timespec="seconds"),
                "quota_message": "drill: a fake quota error (resets in 2 minutes)"}
    if kind == "memory":
        hog = []
        while True:                           # the kernel stops the container at its cap
            hog.append(b"\x01" * (32 << 20))
            progress(f"holding {len(hog) * 32} MB")
    return None


def run(job: dict, timeout: float, watch=None) -> tuple[int, list[str], dict]:
    cfg = settings(job.get("goal", ""))
    worker = os.environ.get("CITY_WORKER", "drill")
    lines: list[str] = [f"drill settings: {cfg}"]
    progress(lines[0])
    fired = False
    for i in range(1, cfg["steps"] + 1):
        name = f"DRILL-{i}.md"
        if (common.WORK / name).exists():
            lines.append(f"step {i}: already done by an earlier run")
            continue
        if cfg["check_network"]:
            why = reachable()
            if why:
                lines.append(why)
                progress(f"network lost: {why}")
                return 1, lines, {"unreachable": True, "unreachable_message": why[:300]}
        wait(cfg["step_seconds"], watch)
        (common.WORK / name).write_text(f"Step {i} of {cfg['steps']}, by {worker}, at {common.now()}.\n")
        commit([name], f"drill step {i}/{cfg['steps']}")
        lines.append(f"step {i}: committed by {worker}")
        progress(lines[-1])
        if stopping(watch):
            return 0, lines, {}
        if cfg["fault"] != "none" and not fired:
            fired = True
            extra = fault(cfg["fault"], lines)
            if extra:
                return 1, lines, extra
    lines.append(f"Done: {cfg['steps']} drill steps committed")
    return 0, lines, {"summary": f"Done: all {cfg['steps']} drill steps are committed.\nTests: none\n"
                                 f"Confidence: high", "model": DEFAULT_MODEL}


def test() -> dict:
    return {"ok": True, "model": DEFAULT_MODEL, "answer": "drill worker: no model to test"}
