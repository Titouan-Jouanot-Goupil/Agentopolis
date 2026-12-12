"""Read-only worker token and planner run usage."""
from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.web.pages import admin, render

router = APIRouter()


def read_planner_estimate(path: Path) -> dict[date, dict[str, int]] | None:
    """Read the planner's numbers-only aggregate, or return None until it exists."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        result = {}
        fields = ("input", "output", "cache_read", "cache_write")
        for day, values in raw.items():
            parsed_day = date.fromisoformat(day)
            if not isinstance(values, dict):
                continue
            result[parsed_day] = {
                field: value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
                for field in fields
                for value in (values.get(field, 0),)
            }
        return result
    except (OSError, ValueError, TypeError):
        return None


def aggregate_jobs(rows: list[dict], today: date) -> dict:
    """Aggregate raw per-job usage rows into worker totals and a daily breakdown."""
    monday = today - timedelta(days=today.weekday())
    workers: dict[str, dict] = {}
    daily: dict[date, dict[str, dict[str, int]]] = {}
    for row in rows:
        worker, day = row.get("worker") or "Unassigned", row["day"]
        item = workers.setdefault(worker, {"today": 0, "today_unknown": 0, "week": 0,
                                          "week_unknown": 0, "total": 0, "total_unknown": 0})
        per_day = daily.setdefault(day, {}).setdefault(worker, {"tokens": 0, "unknown": 0})
        raw = row.get("tokens_used")
        known = raw is not None
        tokens = int(raw) if known else 0
        for key, active in (("today", day == today), ("week", day >= monday), ("total", True)):
            if active:
                item[key] += tokens
                if not known:
                    item[key + "_unknown"] += 1
        per_day["tokens"] += tokens
        per_day["unknown"] += int(not known)
    return {"workers": workers, "daily": daily}


def window_total(rows: list[dict], start: datetime, exclude_job_id: int | None = None) -> int:
    return sum(int(row["tokens_used"]) for row in rows
               if (exclude_job_id is None or row.get("id") != exclude_job_id)
               and row.get("started_at") and row["started_at"] >= start
               and row.get("tokens_used") is not None)


def evaluated_max(hits: list[dict], runs: list[dict], hours: int) -> dict | None:
    """Return the largest known token total in the window ending at any quota hit."""
    best: tuple[int, datetime] | None = None
    for hit in hits:
        at = hit.get("at")
        try:
            at = at if isinstance(at, datetime) else datetime.fromisoformat(str(at).replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            at = at.astimezone(UTC)
        except (ValueError, TypeError):
            continue
        start = at - timedelta(hours=hours)
        total = 0
        for run in runs:
            started = run.get("started_at")
            if not started or run.get("tokens_used") is None:
                continue
            try:
                started = started if isinstance(started, datetime) else datetime.fromisoformat(str(started).replace("Z", "+00:00"))
                if started.tzinfo is None:
                    started = started.replace(tzinfo=UTC)
                started = started.astimezone(UTC)
                if start <= started <= at:
                    total += int(run["tokens_used"])
            except (ValueError, TypeError):
                continue
        if total > 0 and (best is None or total > best[0]):
            best = (total, at)
    return {"tokens": best[0], "at": best[1].isoformat()} if best else None


def valid_quota(config: dict) -> tuple[int | None, int]:
    quota = config.get("quota") if isinstance(config, dict) else None
    quota = quota if isinstance(quota, dict) else {}
    limit = quota.get("tokens")
    hours = quota.get("window_hours", 24)
    if not isinstance(hours, int) or isinstance(hours, bool) or hours <= 0:
        hours = 24
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        limit = None
    return limit, hours


def tokens_left(limit: int | None, used: int) -> int | None:
    return max(limit - used, 0) if limit is not None else None


@router.get("/usage", response_class=HTMLResponse)
async def usage_page(request: Request) -> Response:
    session = await admin(request)
    now = request.app.state.clock().astimezone(UTC)
    since = now - timedelta(days=30)
    jobs = await request.app.state.records.usage_jobs(since)
    planner = await request.app.state.records.usage_planner(since)
    worker_rows = await request.app.state.records.workers_list(include_removed=False)
    observed_state = await request.app.state.records.state_get("observed_limits") or {}
    observed_state = observed_state if isinstance(observed_state, dict) else {}
    observed = observed_state.get("workers", {})
    observed = observed if isinstance(observed, dict) else {}
    missing_observations = False
    window_workers = []
    for worker in worker_rows:
        limit, hours = valid_quota(worker.get("config") or {})
        observation = observed.get(worker["slug"])
        if limit is None and worker["slug"] not in observed:
            try:
                hits = await request.app.state.records.quota_hits_history(worker["id"])
                if hits:
                    hit_times = []
                    for hit in hits:
                        hit_at = hit["at"] if isinstance(hit["at"], datetime) else datetime.fromisoformat(str(hit["at"]).replace("Z", "+00:00"))
                        hit_times.append((hit_at.replace(tzinfo=UTC) if hit_at.tzinfo is None else hit_at).astimezone(UTC))
                    earliest = min(hit_times) - timedelta(hours=hours)
                    runs = await request.app.state.records.usage_window_jobs(worker["id"], earliest.astimezone(UTC))
                    observation = evaluated_max(hits, runs, hours)
                    if observation:
                        observed[worker["slug"]] = observation
                        missing_observations = True
            except Exception:
                observation = None
        observed_limit = observation.get("tokens") if isinstance(observation, dict) else None
        limit_observed = limit is None and isinstance(observed_limit, int) and not isinstance(observed_limit, bool) and observed_limit > 0
        if limit_observed:
            limit = observed_limit
        start = now - timedelta(hours=hours)
        quota_reset = worker.get("last_quota_reset_at")
        if quota_reset:
            try:
                quota_reset = quota_reset if isinstance(quota_reset, datetime) else datetime.fromisoformat(str(quota_reset).replace("Z", "+00:00"))
                if quota_reset.tzinfo is None:
                    quota_reset = quota_reset.replace(tzinfo=UTC)
                start = max(start, quota_reset.astimezone(UTC))
            except (ValueError, TypeError):
                pass
        reset_at = worker.get("resets_at")
        if reset_at and worker.get("status") == "sleeping":
            try:
                reset_at = reset_at if isinstance(reset_at, datetime) else datetime.fromisoformat(str(reset_at).replace("Z", "+00:00"))
                reset_at = reset_at.astimezone(UTC)
            except (ValueError, TypeError):
                reset_at = None
        runs = await request.app.state.records.usage_window_jobs(worker["id"], start)
        used = window_total(runs, start)
        window_workers.append({"name": worker["name"], "limit": limit, "hours": hours, "used": used,
                               "left": tokens_left(limit, used),
                               "percent": min(used * 100 // limit, 100) if limit else 0,
                               "resets_at": reset_at if worker.get("status") == "sleeping" else None,
                               "observed": observation, "limit_observed": limit_observed})
    if missing_observations:
        try:
            observed_state["workers"] = observed
            await request.app.state.records.state_set("observed_limits", observed_state)
        except Exception:
            pass
    aggregate = aggregate_jobs(jobs, now.date())
    days = [now.date() - timedelta(days=i) for i in range(30)]
    planner_by_day = {r["day"]: r for r in planner}
    estimate = read_planner_estimate(Path(os.environ.get("CITY_PLANNER_USAGE_FILE", "/run/planner/usage.json")))
    return render(request, "usage.html", session, workers=aggregate["workers"], daily=aggregate["daily"],
                  window_workers=window_workers,
                  days=days, planner=planner_by_day, planner_estimate=estimate)
