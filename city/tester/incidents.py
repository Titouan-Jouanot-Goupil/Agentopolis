"""Incident reports: a service down, or a worker in error, for longer than
incident_minutes (default 1) sends one incident report to the private status
repo, through the host's reporter. One report per outage: the outage stays
open until the service is back, and a new outage gets a new report.

The tester reads the dispatcher's live snapshot (the City page's) every 15 s.
While a patch run or the tester's own drills hold the queue, services go down
on purpose: an outage then is only reported if it outlasts them.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from city.security import report
from city.web import citymap

log = logging.getLogger("city.tester.incidents")

WATCH_SECONDS = 15
OPEN_KEY = "incidents_open"
HISTORY_KEY = "incidents"
KEEP = 30


def report_incident(message: str) -> object:
    """Queue a tester incident report, including one raised by a security drill."""
    return report.request("incident", message, sender="tester")


def current_outages(view: dict, minutes: int) -> dict[str, str]:
    """{key: message} of what is wrong for longer than `minutes` right now."""
    out: dict[str, str] = {}
    limit = minutes * 60
    for s in view["services"]:
        if s["name"] == "dispatcher" and view["stale"]:
            if citymap.silent_for(view) > limit:     # never at a fresh start, before its first sample
                out["service:dispatcher"] = f"the dispatcher is not reporting ({s['word'].split(': ', 1)[-1]})"
        elif s["color"] == "red" and s["down_s"] > limit:
            out[f"service:{s['name']}"] = f"service {s['name']} is {s['word']} (for {s['down_for']})"
    for w in view["workers"]:
        if w["status"] == "error" and w["error_s"] > limit:
            out[f"worker:{w['slug']}"] = f"worker {w['name']} is in error (for {w['in_state']}): {w['note'][:300]}"
    return out


class IncidentWatch:
    def __init__(self, settings, records, send=None):
        self.settings, self.records = settings, records
        self.send = send or report_incident

    async def check(self) -> list[str]:
        """One pass; returns the messages reported now."""
        records = self.records
        workers = await records.workers_list(include_removed=False)
        claims = await records.claims_paused()
        view = citymap.city_view(await records.live_get(), workers, {}, claims=claims)
        now = current_outages(view, self.settings.incident_minutes)
        state = (await records.state_get(OPEN_KEY)) or {}
        opened = {k: v for k, v in (state.get("open") or {}).items()}
        quiet = bool(claims and claims.get("reason") in ("patching", "testing"))
        sent = []
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        for key, message in now.items():
            entry = opened.setdefault(key, {"since": stamp, "message": message, "reported": False})
            entry["message"] = message
            if not entry["reported"] and not quiet:
                text = (f"Incident: {message}. Seen by the tester at {stamp} UTC; the City page shows it live, "
                        "and its card's page has the last log lines and a Restart button.")
                path = self.send(text)
                entry["reported"] = True
                entry["report"] = "requested" if path else "no status reporter"
                sent.append(message)
                log.warning("incident: %s", message)
        ended = [k for k in opened if k not in now]
        if ended:
            history = ((await records.state_get(HISTORY_KEY)) or {}).get("items") or []
            for key in ended:
                e = opened.pop(key)
                history.insert(0, {**e, "key": key, "ended": stamp})
                log.info("incident over: %s", e["message"])
            await records.state_set(HISTORY_KEY, {"items": history[:KEEP]})
        if opened != (state.get("open") or {}) or sent or ended:
            await records.state_set(OPEN_KEY, {"open": opened})
        return sent

    async def run(self) -> None:
        failing = False
        while True:
            try:
                await self.check()
                failing = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the watch never stops the tester
                if not failing:
                    log.warning("incident watch failed: %s: %s", type(exc).__name__, exc)
                failing = True
            await asyncio.sleep(WATCH_SECONDS)
