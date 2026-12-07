"""Status reports from the security service, through the host's reporter.

The reporter (ops/status.py) runs on the VM as the city user and holds the
status repo's deploy key; containers never see that key. The security service
drops a request file in /srv/city/status/requests/; a systemd path unit of the
city user runs `ops/status.py serve`, which writes and pushes the report, then
leaves a .result file next to the request.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path

REQUESTS = Path(os.environ.get("CITY_STATUS_REQUESTS", "/srv/city/status/requests"))
KINDS = ("patch-pre", "patch-post", "incident", "rollback", "vm-snapshot")


def request(kind: str, message: str, rollback: str | None = None) -> Path | None:
    """Queue a report; None when the requests folder is missing (no reporter)."""
    if kind not in KINDS:
        raise ValueError(kind)
    if not REQUESTS.is_dir():
        return None
    name = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{kind}-{secrets.token_hex(3)}"
    body = {"kind": kind, "message": message[:4000], "rollback": (rollback or "")[:1000],
            "from": "security", "at": datetime.now(UTC).isoformat(timespec="seconds")}
    tmp = REQUESTS / f".{name}.tmp"
    path = REQUESTS / f"{name}.json"
    try:
        tmp.write_text(json.dumps(body))
        os.chmod(tmp, 0o664)
        tmp.rename(path)
    except OSError:
        tmp.unlink(missing_ok=True)
        return None
    return path


async def wait_pushed(path: Path | None, timeout: float = 120) -> tuple[bool, str]:
    """(pushed, why) once the reporter answered, or after timeout."""
    if path is None:
        return False, "no status reporter: /srv/city/status/requests is missing"
    result = path.with_suffix(".result")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result.is_file():
            try:
                data = json.loads(result.read_text())
            except ValueError:
                data = {}
            return bool(data.get("pushed")), str(data.get("error") or data.get("report") or "")
        await asyncio.sleep(2)
    return False, f"the reporter did not answer within {timeout:.0f} s (queued: it goes out with the next push)"
