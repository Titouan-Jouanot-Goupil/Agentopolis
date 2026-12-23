"""Test runs, findings and crash drills."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from city.records.base import Base


class TestingRecords(Base):
    async def table_counts(self) -> dict[str, int]:
        """Every table of the public schema with its row count (the restore test compares them)."""
        from city.tester.restore import COUNTS_SQL

        return {r["table_name"]: int(r["n"]) for r in await self._all(COUNTS_SQL)}

    async def test_start(self, kind: str, trigger: str) -> int:
        row = await self._one("INSERT INTO test_runs (kind, trigger) VALUES (%s, %s) RETURNING id",
                              (kind[:60], trigger[:200]))
        return row["id"]

    async def test_update(self, run_id: int, log: str, summary: dict | None = None) -> None:
        if summary is None:
            await self._exec("UPDATE test_runs SET log = %s WHERE id = %s", (log[-30000:], run_id))
        else:
            await self._exec("UPDATE test_runs SET log = %s, summary = %s WHERE id = %s",
                             (log[-30000:], Jsonb(summary), run_id))

    async def test_finish(self, run_id: int, result: str, summary: dict, log: str) -> None:
        await self._exec(
            "UPDATE test_runs SET finished_at = now(), result = %s, summary = %s, log = %s WHERE id = %s",
            (result, Jsonb(summary), log[-30000:], run_id),
        )

    async def test_run(self, run_id: int) -> dict | None:
        return await self._one("SELECT * FROM test_runs WHERE id = %s", (run_id,))

    async def test_runs(self, limit: int = 30, kind: str | None = None) -> list[dict]:
        if kind:
            return await self._all(
                "SELECT id, kind, trigger, started_at, finished_at, result, summary FROM test_runs"
                " WHERE kind = %s ORDER BY id DESC LIMIT %s", (kind, limit))
        return await self._all(
            "SELECT id, kind, trigger, started_at, finished_at, result, summary FROM test_runs"
            " ORDER BY id DESC LIMIT %s", (limit,))

    async def test_last(self) -> dict[str, dict]:
        """The last finished run of each kind: {kind: {id, finished_at, result, summary}}."""
        rows = await self._all(
            "SELECT DISTINCT ON (kind) id, kind, started_at, finished_at, result, summary FROM test_runs"
            " WHERE finished_at IS NOT NULL ORDER BY kind, id DESC")
        return {r["kind"]: r for r in rows}

    async def drill_history(self, per_drill: int = 2) -> dict[str, list[dict]]:
        """The last results of each crash drill (kind drill:<name>), newest first."""
        rows = await self._all(
            "SELECT * FROM (SELECT id, kind, finished_at, result, summary,"
            "  row_number() OVER (PARTITION BY kind ORDER BY id DESC) AS n"
            "  FROM test_runs WHERE kind LIKE 'drill:%%' AND finished_at IS NOT NULL) t"
            " WHERE n <= %s ORDER BY kind, id DESC", (per_drill,))
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["kind"].split(":", 1)[1], []).append(r)
        return out

    async def tests_interrupted(self) -> int:
        return await self._exec(
            "UPDATE test_runs SET finished_at = now(), result = 'failed',"
            " summary = coalesce(summary, '{}'::jsonb) || jsonb_build_object('interrupted', true),"
            " log = log || E'\\ninterrupted by a restart of the tester'"
            " WHERE finished_at IS NULL")

    async def findings_sync(self, source: str, items: list[dict], *, scope: list[str] | None = None) -> dict:
        """Store what one run of a source found: {key, severity, title, detail}.
        New keys are opened (or reopened), known ones refreshed; open findings of
        this source that the run no longer reports are resolved. With scope (key
        prefixes), only findings under those prefixes can be resolved: a run that
        checked part of a source leaves the rest alone. Returns
        {"new": [finding rows opened now], "resolved": n}."""
        new: list[dict] = []
        keys = [i["key"][:300] for i in items]
        async with self.pool.connection() as conn, conn.transaction():
            for i in items:
                cur = await conn.execute(
                    "INSERT INTO findings (source, key, severity, title, detail) VALUES (%s, %s, %s, %s, %s)"
                    " ON CONFLICT (source, key) DO UPDATE SET severity = EXCLUDED.severity,"
                    "  title = EXCLUDED.title, detail = EXCLUDED.detail, last_seen = now(),"
                    "  first_seen = CASE WHEN findings.status = 'resolved' THEN now() ELSE findings.first_seen END,"
                    "  reported_at = CASE WHEN findings.status = 'resolved' THEN NULL ELSE findings.reported_at END,"
                    "  resolved_at = NULL, status = 'open'"
                    " RETURNING *, (xmax = 0) AS inserted, (first_seen = last_seen) AS fresh",
                    (source, i["key"][:300], i["severity"], i["title"][:300], (i.get("detail") or "")[:4000]))
                row = await cur.fetchone()
                if row["inserted"] or row["fresh"]:
                    new.append(row)
            where = "source = %s AND status = 'open' AND NOT (key = ANY(%s))"
            args: list = [source, keys]
            if scope is not None:
                where += " AND key LIKE ANY(%s)"
                args.append([p.replace("%", r"\%").replace("_", r"\_") + "%" for p in scope])
            cur = await conn.execute(
                f"UPDATE findings SET status = 'resolved', resolved_at = now() WHERE {where}", args)
            resolved = cur.rowcount
        red = [row for row in new if str(row.get("severity", "")).lower() in ("critical", "high")]
        if red:
            from city.notify_push import push_all
            await push_all(self, "Security alert", str(red[0].get("title") or "A high severity finding was raised"),
                           "/city/security")
        return {"new": new, "resolved": resolved}

    async def findings_list(self, status: str = "open", limit: int = 200) -> list[dict]:
        return await self._all(
            "SELECT * FROM findings WHERE status = %s ORDER BY"
            " array_position(ARRAY['critical','high','medium','low','info'], severity), last_seen DESC LIMIT %s",
            (status, limit))

    async def findings_counts(self) -> dict[str, int]:
        rows = await self._all("SELECT severity, count(*) AS n FROM findings WHERE status = 'open' GROUP BY severity")
        return {r["severity"]: r["n"] for r in rows}

    async def findings_mark_reported(self, ids: list[int]) -> None:
        if ids:
            await self._exec("UPDATE findings SET reported_at = now() WHERE id = ANY(%s)", (ids,))

    async def findings_unreported(self, severities: tuple[str, ...] = ("critical", "high", "medium")) -> list[dict]:
        return await self._all(
            "SELECT * FROM findings WHERE status = 'open' AND reported_at IS NULL AND severity = ANY(%s)"
            " ORDER BY id", (list(severities),))
