"""The small state the services share (city_state), the live map, previews, phones, events."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from city.records.base import Base, JOB_COLUMNS, JOB_FROM, LIVE_KEEP_DAYS


class StateRecords(Base):
    async def usage_planner(self, since: datetime) -> list[dict]:
        return await self._all(
            "SELECT (started_at AT TIME ZONE 'UTC')::date AS day, count(*) AS runs,"
            " COALESCE(sum(EXTRACT(EPOCH FROM (COALESCE(finished_at, now()) - started_at)) / 60), 0) AS minutes"
            " FROM planner_reviews WHERE started_at >= %s GROUP BY day ORDER BY day", (since,))

    async def settings_overrides(self) -> list[dict]:
        return await self._all("SELECT key, value, updated_at FROM settings_overrides ORDER BY key")

    async def settings_override_set(self, key: str, value: Any) -> None:
        await self._exec(
            "INSERT INTO settings_overrides (key, value, updated_at) VALUES (%s, %s, now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (key, Jsonb(value)),
        )

    async def settings_override_delete(self, key: str) -> None:
        await self._exec("DELETE FROM settings_overrides WHERE key = %s", (key,))

    async def stats_save(self, snapshot: dict) -> None:
        await self._exec(
            "INSERT INTO city_state (key, value) VALUES ('vm_stats', %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (Jsonb(snapshot),),
        )

    async def stats_get(self) -> dict | None:
        """The dispatcher's last snapshot, with when it was saved."""
        row = await self._one("SELECT value, updated_at FROM city_state WHERE key = 'vm_stats'")
        return {**row["value"], "saved_at": row["updated_at"]} if row else None

    async def state_get(self, key: str) -> dict | None:
        row = await self._one("SELECT value, updated_at FROM city_state WHERE key = %s", (key,))
        # The row's time as "at", unless the value stores its own "at" (an ISO string).
        return {"at": row["updated_at"], **row["value"]} if row else None

    async def state_set(self, key: str, value: dict) -> None:
        # state_get adds the row's updated_at as "at" (a datetime): drop it when a read value is
        # written back, or Jsonb cannot serialize it.
        if isinstance(value.get("at"), datetime):
            value = {k: v for k, v in value.items() if k != "at"}
        await self._exec(
            "INSERT INTO city_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            (key, Jsonb(value)),
        )

    async def state_delete(self, key: str) -> bool:
        return await self._exec("DELETE FROM city_state WHERE key = %s", (key,)) == 1

    async def push_subscriptions(self) -> list[dict]:
        return await self._all("SELECT endpoint, p256dh, auth FROM push_subscriptions ORDER BY id")

    async def push_subscription_add(self, endpoint: str, p256dh: str, auth: str, admin_id: int | None = None) -> None:
        await self._exec(
            "INSERT INTO push_subscriptions (endpoint, p256dh, auth, admin_id)"
            " VALUES (%s, %s, %s, (SELECT id FROM admins WHERE id = %s))"
            " ON CONFLICT (endpoint) DO UPDATE SET p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth,"
            " admin_id = EXCLUDED.admin_id", (endpoint, p256dh, auth, admin_id),
        )

    async def push_queue_add(self, title: str, body: str, url: str) -> None:
        await self._exec("INSERT INTO push_queue (title, body, url) VALUES (%s, %s, %s)", (title, body, url))

    async def push_queue_waiting(self) -> int:
        row = await self._one("SELECT count(*) AS n FROM push_queue")
        return int(row["n"])

    async def push_queue_take(self) -> list[dict]:
        rows = await self._all("DELETE FROM push_queue RETURNING id, title, body, url,"
                               " created_at > now() - interval '1 hour' AS fresh")
        return [r for r in sorted(rows, key=lambda r: r["id"]) if r["fresh"]]

    async def push_subscription_delete(self, endpoint: str) -> None:
        await self._exec("DELETE FROM push_subscriptions WHERE endpoint = %s", (endpoint,))

    async def live_save(self, key: str, value: dict) -> None:
        """The dispatcher's live snapshot (every 2 s) in an unlogged table: no WAL."""
        await self._exec(
            "INSERT INTO live_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()", (key, Jsonb(value)))

    async def live_get(self, key: str = "live") -> dict | None:
        row = await self._one("SELECT value, updated_at, now() AS db_now FROM live_state WHERE key = %s", (key,))
        if not row:
            return None
        return {**row["value"], "saved_at": row["updated_at"], "age_s": (row["db_now"] - row["updated_at"]).total_seconds()}

    async def live_minutes_add(self, rows: list[tuple]) -> None:
        if not rows:
            return
        async with self.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO live_minutes (at, kind, name, state, rx_bps, tx_bps, cpu, mem)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", rows)

    async def live_minutes_prune(self, days: int = LIVE_KEEP_DAYS) -> int:
        return await self._exec("DELETE FROM live_minutes WHERE at < now() - make_interval(days => %s)", (days,))

    async def live_minutes_for(self, kind: str, name: str, hours: int = 24) -> list[dict]:
        return await self._all(
            "SELECT at, state, rx_bps, tx_bps, cpu, mem FROM live_minutes WHERE kind = %s AND name = %s"
            " AND at > now() - make_interval(hours => %s) ORDER BY at", (kind, name, hours))

    async def city_pause(self, by: str) -> None:
        """Pause the whole city: no job or preview build starts; running ones finish."""
        await self.state_set("city_paused", {"by": by[:100]})
        await self.notify("claims")

    async def city_resume(self) -> bool:
        done = await self.state_delete("city_paused")
        if done:
            await self.notify("claims")
        return done

    async def city_paused(self) -> dict | None:
        return await self.state_get("city_paused")

    async def preview_request(self, job_id: int, by: str) -> bool:
        """Ask for a (new) preview build; False while one is waiting or building."""
        n = await self._exec(
            "INSERT INTO previews (job_id, requested_by) VALUES (%s, %s)"
            " ON CONFLICT (job_id) DO UPDATE SET status = 'pending', requested_by = EXCLUDED.requested_by,"
            " error = NULL, log = '', created_at = now(), started_at = NULL, finished_at = NULL"
            " WHERE previews.status NOT IN ('pending', 'building')", (job_id, by[:100]))
        if n:
            await self.notify("preview")
        return n == 1

    async def preview_get(self, job_id: int) -> dict | None:
        return await self._one("SELECT * FROM previews WHERE job_id = %s", (job_id,))

    async def preview_claim(self) -> dict | None:
        return await self._one(
            "UPDATE previews SET status = 'building', started_at = now() WHERE job_id = ("
            " SELECT job_id FROM previews WHERE status = 'pending' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)"
            " RETURNING *")

    async def preview_output(self, job_id: int, log: str) -> None:
        await self._exec("UPDATE previews SET log = %s WHERE job_id = %s AND status = 'building'", (log, job_id))

    async def preview_finish(self, job_id: int, ok: bool, log: str, error: str | None = None,
                             head: str | None = None) -> None:
        await self._exec(
            "UPDATE previews SET status = %s, log = %s, error = %s, head = COALESCE(%s, head), finished_at = now()"
            " WHERE job_id = %s", ("ready" if ok else "failed", log, (error or None) and error[:2000], head, job_id))
        await self.job_review_news(job_id)

    async def job_review_news(self, job_id: int) -> None:
        """Something the planner waits for arrived on a job in review: the next review sees it as new."""
        await self._exec("UPDATE jobs SET updated_at = now() WHERE id = %s AND status = 'in_review'", (job_id,))

    async def preview_job_ids(self) -> set[int]:
        return {r["job_id"] for r in await self._all("SELECT job_id FROM previews")}

    async def previews_interrupted(self) -> int:
        return await self._exec(
            "UPDATE previews SET status = 'failed', error = 'interrupted by a dispatcher restart: build it again',"
            " finished_at = now() WHERE status = 'building'")

    async def jobs_awaiting_review(self) -> list[dict]:
        """Jobs in review whose build check (if any) is over and whose worker pre-review (if any)
        has answered or waited 6 hours: what an automatic review may take. Review jobs never."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.status = 'in_review' AND p.status <> 'archived'"
            " AND j.kind NOT IN ('review', 'chat', 'idea')"     # ideas wait for the admin
            " AND (b.status IS NULL OR b.status NOT IN ('pending', 'building'))"
            " AND (j.pre_review IS NULL OR j.pre_review->>'status' <> 'pending'"
            "      OR (j.pre_review->>'filed')::timestamptz < now() - interval '6 hours') ORDER BY j.id")

    async def jobs_needing_pre_review(self) -> list[dict]:
        """Work jobs in review with a finished build check and no worker pre-review yet."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.status = 'in_review' AND j.kind = 'work'"
            " AND j.questions IS NULL AND j.pre_review IS NULL AND p.status = 'active'"
            " AND (b.status IS NULL OR b.status NOT IN ('pending', 'building')) ORDER BY j.id LIMIT 20")

    async def pre_reviews_done(self) -> list[dict]:
        """Review jobs that finished (in review, failed or cancelled) and are not collected yet."""
        return await self._all(
            f"SELECT {JOB_COLUMNS} {JOB_FROM} WHERE j.kind = 'review' AND j.status IN ('in_review', 'failed', 'cancelled')"
            " AND j.pre_review IS NULL ORDER BY j.id LIMIT 20")

    async def pre_reviews_orphaned(self) -> list[int]:
        """Unfinished review jobs nobody waits for: their job left review, or a newer one replaced them."""
        rows = await self._all(
            "SELECT r.id FROM jobs r LEFT JOIN jobs t ON t.id = substring(r.title from '^Review #([0-9]+):')::bigint"
            " WHERE r.kind = 'review' AND r.status IN ('ready', 'retry', 'claimed')"
            " AND (t.id IS NULL OR t.status <> 'in_review' OR t.pre_review->>'review_job' IS DISTINCT FROM r.id::text)"
            " AND r.created_at < now() - interval '1 minute'")
        return [row["id"] for row in rows]

    async def job_pre_review_set(self, job_id: int, value: dict, in_report: bool = False) -> None:
        """Keep a pre-review state on a job; with in_report, also under "pre_review" in its report
        (what the planner reads with get_report)."""
        if in_report:
            await self._exec("UPDATE jobs SET pre_review = %s,"
                             " report = coalesce(report, '{}'::jsonb) || jsonb_build_object('pre_review', %s::jsonb)"
                             " WHERE id = %s", (Jsonb(value), Jsonb(value), job_id))
            await self.job_review_news(job_id)
        else:
            await self._exec("UPDATE jobs SET pre_review = %s WHERE id = %s", (Jsonb(value), job_id))

    async def event(self, job_id: int | None, worker_id: int | None, kind: str, payload: dict) -> None:
        await self._exec(
            "INSERT INTO events (job_id, worker_id, kind, payload) VALUES (%s, %s, %s, %s)",
            (job_id, worker_id, kind, Jsonb(payload)),
        )

    async def events_for_job(self, job_id: int, limit: int = 100) -> list[dict]:
        return await self._all(
            "SELECT e.*, w.name AS worker_name FROM events e LEFT JOIN workers w ON w.id = e.worker_id"
            " WHERE e.job_id = %s ORDER BY e.id DESC LIMIT %s",
            (job_id, limit),
        )
