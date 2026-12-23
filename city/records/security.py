"""Scans, vulnerabilities, patch runs, security tasks, backups and tool releases."""

from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

from city.records.base import Base


class SecurityRecords(Base):
    async def scan_start(self, trigger: str) -> int:
        row = await self._one("INSERT INTO scans (trigger) VALUES (%s) RETURNING id", (trigger,))
        return row["id"]

    async def scan_finish(self, scan_id: int, result: str, summary: dict, log: str) -> None:
        await self._exec(
            "UPDATE scans SET finished_at = now(), result = %s, summary = %s, log = %s WHERE id = %s",
            (result, Jsonb(summary), log[-20000:], scan_id),
        )

    async def scans_recent(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM scans ORDER BY id DESC LIMIT %s", (limit,))

    async def vulns_record(self, component: str, items: list[dict]) -> dict:
        """Replace one component's findings: new ones open, seen ones stay, the ones
        no longer found are patched. Returns {"new": n, "patched": n}."""
        async with self.pool.connection() as conn, conn.transaction():
            keys = []
            new = 0
            for v in items:
                key = (component, v["package"][:200], (v.get("installed") or "")[:100], v["cve"][:100])
                keys.append(key)
                cur = await conn.execute(
                    "INSERT INTO vulns (component, package, installed, cve, fixed_in, severity, kind, title, status)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (component, package, installed, cve) DO UPDATE SET"
                    "  fixed_in = EXCLUDED.fixed_in, severity = EXCLUDED.severity, kind = EXCLUDED.kind,"
                    "  title = EXCLUDED.title, status = EXCLUDED.status, last_seen = now(),"
                    "  patched_at = NULL"
                    " RETURNING (xmax = 0) AS inserted",
                    (*key, (v.get("fixed_in") or "")[:200], v["severity"], (v.get("kind") or "")[:50],
                     (v.get("title") or "")[:300], v.get("status") or "open"),
                )
                row = await cur.fetchone()
                new += bool(row and row["inserted"])
            cur = await conn.execute(
                "UPDATE vulns SET status = 'patched', patched_at = now()"
                " WHERE component = %s AND status <> 'patched'"
                " AND (package, installed, cve) NOT IN (SELECT * FROM unnest(%s::text[], %s::text[], %s::text[]))",
                (component, [k[1] for k in keys], [k[2] for k in keys], [k[3] for k in keys]),
            )
            return {"new": new, "patched": cur.rowcount}

    async def vulns_forget(self, keep_components: list[str]) -> int:
        """A component the city no longer has (a removed image): its findings are closed."""
        return await self._exec(
            "UPDATE vulns SET status = 'patched', patched_at = now()"
            " WHERE status <> 'patched' AND NOT (component = ANY(%s))", (keep_components,))

    async def vulns_open(self, component: str | None = None, severities: list[str] | None = None,
                         limit: int = 500) -> list[dict]:
        return await self._all(
            "SELECT * FROM vulns WHERE status <> 'patched'"
            " AND (%(c)s::text IS NULL OR component = %(c)s)"
            " AND (%(s)s::text[] IS NULL OR severity = ANY(%(s)s))"
            " ORDER BY array_position(ARRAY['CRITICAL','HIGH','MEDIUM','LOW','UNKNOWN'], severity),"
            "  component, package, cve LIMIT %(n)s",
            {"c": component, "s": severities, "n": limit},
        )

    async def vulns_counts(self) -> dict[str, dict[str, int]]:
        """{component: {severity: open count}}."""
        rows = await self._all(
            "SELECT component, severity, count(*) AS n FROM vulns WHERE status <> 'patched'"
            " GROUP BY component, severity")
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["component"], {})[r["severity"]] = r["n"]
        return out

    async def vulns_patched_recent(self, days: int = 7, limit: int = 50) -> list[dict]:
        return await self._all(
            "SELECT * FROM vulns WHERE status = 'patched' AND patched_at > now() - make_interval(days => %s)"
            " ORDER BY patched_at DESC LIMIT %s", (days, limit))

    async def patch_start(self, trigger: str) -> int:
        row = await self._one("INSERT INTO patch_runs (trigger) VALUES (%s) RETURNING id", (trigger,))
        return row["id"]

    async def patch_update(self, run_id: int, images: list[dict], log: str,
                           result: str | None = None) -> None:
        await self._exec(
            "UPDATE patch_runs SET images = %s, log = %s,"
            " result = COALESCE(%s, result), finished_at = CASE WHEN %s::text IS NULL THEN NULL ELSE now() END"
            " WHERE id = %s",
            (Jsonb(images), log[-50000:], result, result, run_id),
        )

    async def patch_runs(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM patch_runs ORDER BY id DESC LIMIT %s", (limit,))

    async def patch_running(self) -> dict | None:
        """The newest patch run that is still recent and unfinished."""
        return await self._one(
            "SELECT * FROM patch_runs WHERE result IS NULL"
            " AND started_at > now() - interval '6 hours' ORDER BY started_at DESC LIMIT 1")

    async def patch_run(self, run_id: int) -> dict | None:
        return await self._one("SELECT * FROM patch_runs WHERE id = %s", (run_id,))

    async def patch_interrupted(self) -> int:
        """Runs left without an end by a restart of the security container."""
        return await self._exec(
            "UPDATE patch_runs SET result = 'failed', finished_at = now(),"
            " log = log || E'\\ninterrupted: the security service restarted' WHERE result IS NULL")

    async def stask_create(self, kind: str, requested_by: str, options: dict | None = None) -> int | None:
        """None when a task of this kind is already waiting or running."""
        row = await self._one(
            "INSERT INTO security_tasks (kind, options, requested_by) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING RETURNING id",
            (kind, Jsonb(options or {}), requested_by[:100]),
        )
        return row["id"] if row else None

    async def stask_claim(self, kinds: tuple[str, ...] | list[str], *,
                          exclude_requested_by: tuple[str, ...] | list[str] = (),
                          only_requested_by: tuple[str, ...] | list[str] = ()) -> dict | None:
        """The oldest pending task of these kinds (the security service and the
        tester share the queue, each with its own kinds)."""
        filters = ""
        params: list = [list(kinds)]
        if only_requested_by:
            filters += " AND requested_by = ANY(%s)"
            params.append(list(only_requested_by))
        if exclude_requested_by:
            filters += " AND requested_by <> ALL(%s)"
            params.append(list(exclude_requested_by))
        return await self._one(
            "UPDATE security_tasks SET status = 'running', started_at = now() WHERE id = ("
            " SELECT id FROM security_tasks WHERE status = 'pending' AND kind = ANY(%s)"
            + filters + " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)"
            " RETURNING *", tuple(params))

    async def stask_finish(self, task_id: int, ok: bool, error: str | None = None) -> None:
        await self._exec(
            "UPDATE security_tasks SET status = %s, error = %s, finished_at = now() WHERE id = %s",
            ("done" if ok else "failed", (error or None) and error[:2000], task_id),
        )

    async def stasks_open(self) -> list[dict]:
        return await self._all(
            "SELECT * FROM security_tasks WHERE status IN ('pending', 'running') ORDER BY id")

    async def stask_get(self, task_id: int) -> dict | None:
        return await self._one("SELECT * FROM security_tasks WHERE id = %s", (task_id,))

    async def stasks_recent(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM security_tasks ORDER BY id DESC LIMIT %s", (limit,))

    async def stasks_interrupted(self, kinds: tuple[str, ...] | list[str], who: str = "the security service") -> int:
        return await self._exec(
            "UPDATE security_tasks SET status = 'failed', finished_at = now(),"
            " error = COALESCE(error, %s)"
            " WHERE status = 'running' AND kind = ANY(%s)", (f"interrupted by a restart of {who}", list(kinds)))

    async def backup_record(self, file: str, size: int, ok: bool, error: str | None = None) -> None:
        await self._exec(
            "INSERT INTO backups (file, bytes, result, error) VALUES (%s, %s, %s, %s)",
            (file, size, "ok" if ok else "failed", (error or None) and error[:2000]),
        )

    async def backups_recent(self, limit: int = 14) -> list[dict]:
        return await self._all("SELECT * FROM backups ORDER BY id DESC LIMIT %s", (limit,))

    async def release_save(self, tool: str, images: str, installed: str, latest: str,
                           latest_at: datetime | None, cooldown_ends: datetime | None,
                           error: str | None = None) -> None:
        await self._exec(
            "INSERT INTO tool_releases (tool, images, installed, latest, latest_at, cooldown_ends, error)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (tool) DO UPDATE SET images = EXCLUDED.images, installed = EXCLUDED.installed,"
            "  latest = CASE WHEN EXCLUDED.error IS NULL THEN EXCLUDED.latest ELSE tool_releases.latest END,"
            "  latest_at = CASE WHEN EXCLUDED.error IS NULL THEN EXCLUDED.latest_at ELSE tool_releases.latest_at END,"
            "  cooldown_ends = CASE WHEN EXCLUDED.error IS NULL THEN EXCLUDED.cooldown_ends"
            "   ELSE tool_releases.cooldown_ends END,"
            "  checked_at = now(), error = EXCLUDED.error",
            (tool, images, installed, latest, latest_at, cooldown_ends, (error or None) and error[:500]),
        )

    async def releases(self) -> list[dict]:
        return await self._all("SELECT * FROM tool_releases ORDER BY tool")
