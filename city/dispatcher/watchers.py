"""What the dispatcher watches all the time for the website: settings.toml and its overrides, the
planner's notes for the admin, and Docker's live numbers."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from city.config import Settings, apply_overrides
from city.dispatcher.live import LIVE_SECONDS, LOG_SECONDS, LiveSampler, MINUTE, worker_color
from city.dispatcher.settings_watch import settings_diff
from city.dispatcher.stats import SAMPLE_SECONDS, Sampler
from city.web.admin_notes import extract as extract_admin_notes

log = logging.getLogger("city.dispatcher")
SETTINGS_WATCH_SECONDS = 60                     # refresh saved settings overrides once a minute
ADMIN_NOTES_WATCH_SECONDS = 60


async def reload_settings(base: Settings, records) -> Settings:
    """Apply database overrides to startup settings, validating editable values."""
    return apply_overrides(base, await records.settings_overrides())


class Watchers:
    """Part of the Dispatcher (service.py), which holds the state these methods read."""

    async def watch_settings(self) -> None:
        """Refresh editable overrides and record settings.toml changes for review."""
        while True:
            try:
                try:
                    self.settings = await reload_settings(self.base_settings, self.records)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a bad override must not stop file watching
                    log.warning("settings override reload failed: %s: %s", type(exc).__name__, exc)
                previous = await self.records.state_get("settings_watch")
                previous = {k: v for k, v in (previous or {}).items() if k != "at"}
                try:
                    content = Path(self.settings_path).read_bytes()
                except OSError:
                    current = {**previous, "read_error": True}
                    entry = None if previous.get("read_error") else {
                        "at": datetime.now(UTC).isoformat(), "changed_keys": ["<read error>"], "alert": True,
                        "error": "settings.toml could not be read"}
                else:
                    current, entry = settings_diff(previous or None, content)
                if entry:
                    entries = await self.records.state_get("settings_changes") or {}
                    history = entries.get("entries", [])
                    history = ([entry] + [e for e in history if isinstance(e, dict)])[:50]
                    await self.records.state_set("settings_changes", {"entries": history})
                    log.warning("settings.toml changed%s: %s", " (alert)" if entry.get("alert") else "",
                                ", ".join(entry.get("changed_keys", [])))
                    if entry.get("alert"):
                        from city.notify_push import push_all
                        await push_all(self.records, "Security alert", "A sensitive settings change was detected",
                                       "/city/security")
                await self.records.state_set("settings_watch", current)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - watching must not stop dispatch
                log.warning("settings.toml watch failed: %s: %s", type(exc).__name__, exc)
            await asyncio.sleep(SETTINGS_WATCH_SECONDS)

    async def read_admin_notes(self) -> None:
        """Refresh the database copy of the planner's admin section once."""
        path = self.projects_root / "CLAUDE.md"
        try:
            try:
                stat_result = path.stat()
                content = path.read_text(encoding="utf-8")
                mtime = datetime.fromtimestamp(stat_result.st_mtime, UTC).isoformat()
            except FileNotFoundError:
                content, mtime = "", None
            section = extract_admin_notes(content)
            previous = await self.records.state_get("admin_notes")
            if previous is None or previous.get("section") != section:
                await self.records.state_set("admin_notes", {"section": section, "mtime": mtime})
        except Exception as exc:  # noqa: BLE001 - notes must never stop dispatch
            self.warn_once("admin_notes_watch", "admin notes watch failed: %s: %s", type(exc).__name__, exc)

    async def watch_admin_notes(self) -> None:
        while True:
            await self.read_admin_notes()
            await asyncio.sleep(ADMIN_NOTES_WATCH_SECONDS)

    async def sample_stats(self) -> None:
        """The Status page's numbers, every minute. Never stops the dispatcher."""
        sampler = Sampler(self.docker, self.projects_root)
        failing = False
        while True:
            try:
                await self.records.stats_save(await sampler.snapshot())
                failing = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not failing:
                    log.warning("status sample failed: %s: %s", type(exc).__name__, exc)
                failing = True
            await asyncio.sleep(SAMPLE_SECONDS)

    def live_state(self) -> dict:
        return {"running": len(self.jobs), "previews": sorted(self.previews), "max_running": self.settings.max_running,
                "waiting_memory": "memory" in self._warned}

    async def sample_live(self) -> None:
        """The City page's live state, every LIVE_SECONDS. Never stops the dispatcher."""
        try:
            prev = await self.records.live_get() or {}
        except Exception:  # noqa: BLE001
            prev = {}
        sampler = LiveSampler(self.docker, self.settings.compose_project, prev.get("known"),
                              output_at=self.output_at.get)
        for svc, entry in (prev.get("services") or {}).items():
            if isinstance(entry, dict) and entry.get("down_since"):
                sampler.down_since[svc] = float(entry["down_since"])
        last_logs = last_prune = time.monotonic() - 3600
        last_minute = time.monotonic()
        failing = False
        while True:
            started = time.monotonic()
            try:
                snap = await sampler.snapshot()
                snap["dispatcher"] = self.live_state()
                await self.records.live_save("live", snap)
                if started - last_logs >= LOG_SECONDS:
                    last_logs = started
                    await self.records.live_save("live_logs", await sampler.service_logs(snap))
                if started - last_minute >= MINUTE:
                    last_minute = started
                    at = datetime.now(UTC).replace(second=0, microsecond=0)
                    await self.records.live_minutes_add(await self.worker_minutes(sampler.minute_rows(at), at))
                if started - last_prune >= 3600:
                    last_prune = started
                    await self.records.live_minutes_prune()
                    await self.prune_previews()
                failing = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not failing:
                    log.warning("live sample failed: %s: %s", type(exc).__name__, exc)
                failing = True
            await asyncio.sleep(max(0.2, LIVE_SECONDS - (time.monotonic() - started)))

    async def worker_minutes(self, rows: list[tuple], at: datetime) -> list[tuple]:
        """Every worker gets a minute row with its state (the sampler only sees the
        ones with a running container)."""
        traffic = {r[2]: r for r in rows if r[1] == "worker"}
        out = [r for r in rows if r[1] != "worker"]
        for w in await self.records.workers_list(include_removed=False):
            color = worker_color(w["status"], w.get("running") or 0)
            r = traffic.get(w["slug"])
            out.append((at, "worker", w["slug"], color, r[4] if r else 0.0, r[5] if r else 0.0,
                        r[6] if r else None, r[7] if r else None))
        return out
