"""The planner's notes that need the admin."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.web.admin_notes import blocks
from city.web.pages import admin, render

router = APIRouter()


@router.get("/for-admins", response_class=HTMLResponse)
async def admin_notes_page(request: Request) -> Response:
    session = await admin(request)
    state = await request.app.state.records.state_get("admin_notes") or {}
    section = state.get("section", "")
    return render(request, "admin_notes.html", session, blocks=blocks(section), updated=state.get("at"))
