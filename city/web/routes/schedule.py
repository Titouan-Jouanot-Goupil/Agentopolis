"""The Schedule page: what the city will do by itself today and in the coming days."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city import audits, schedule
from city.web.i18n import tr
from city.web.localtime import local
from city.web.pages import render, signed_in

router = APIRouter()


@router.get("/schedule", response_class=HTMLResponse)
async def schedule_page(request: Request) -> Response:
    session = await signed_in(request)          # members may read the schedule (no forms on it)
    records = request.app.state.records
    settings = request.app.state.settings
    now = datetime.now(UTC)
    days = 7 if request.query_params.get("range") != "day" else 1
    items = schedule.events(
        settings, now, days=days,
        projects=await records.project_list(include_archived=False),
        workers=await records.workers_list(include_removed=False),
        audit=audits.normalize(await records.state_get(audits.STATE_KEY)),
        audit_last=(await records.state_get(audits.LAST_KEY) or {}).get("date"),
        self_deploy=await records.state_get("self_deploy") or {},
        self_publish=await records.state_get("self_publish") or {})
    by_day: dict[str, list[dict]] = {}
    for e in items:
        at = local(e["at"])
        by_day.setdefault(f'{tr(at.strftime("%A"))} {at:%d} {tr(at.strftime("%B"))}', []).append(e)
    return render(request, "schedule.html", session, by_day=by_day, days=days, now=now,
                  recurring=schedule.recurring(settings))
