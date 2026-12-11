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
    observed = observed_state.get("workers", {})
    window_workers = []
    for worker in worker_rows:
        limit, hours = valid_quota(worker.get("config") or {})
        observation = observed.get(worker["slug"])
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
    aggregate = aggregate_jobs(jobs, now.date())
    days = [now.date() - timedelta(days=i) for i in range(30)]
    planner_by_day = {r["day"]: r for r in planner}
    estimate = read_planner_estimate(Path(os.environ.get("CITY_PLANNER_USAGE_FILE", "/run/planner/usage.json")))
    return render(request, "usage.html", session, workers=aggregate["workers"], daily=aggregate["daily"],
                  window_workers=window_workers,
                  days=days, planner=planner_by_day, planner_estimate=estimate)
