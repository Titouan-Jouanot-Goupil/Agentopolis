"""Read-only worker token and planner run usage."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.web.pages import admin, render

router = APIRouter()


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


@router.get("/usage", response_class=HTMLResponse)
async def usage_page(request: Request) -> Response:
    session = await admin(request)
    now = request.app.state.clock().astimezone(UTC)
    since = now - timedelta(days=30)
    jobs = await request.app.state.records.usage_jobs(since)
    planner = await request.app.state.records.usage_planner(since)
    aggregate = aggregate_jobs(jobs, now.date())
    days = [now.date() - timedelta(days=i) for i in range(30)]
    planner_by_day = {r["day"]: r for r in planner}
    return render(request, "usage.html", session, workers=aggregate["workers"], daily=aggregate["daily"],
                  days=days, planner=planner_by_day)
