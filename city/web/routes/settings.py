"""Settings: the values in settings.toml (read-only here: no container can write
that file) and the paid-worker lock.

The first lock of a paid worker needs both allow_paid_workers = true in
settings.toml AND PAID typed on this page. The dispatcher clears the typed
confirmation whenever it starts with allow_paid_workers = false.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.web.pages import admin, checked_form, go, render

router = APIRouter()

CONFIRM_WORD = "PAID"


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> Response:
    session = await admin(request)
    settings = request.app.state.settings
    records = request.app.state.records
    workers = await records.workers_list(include_removed=False)
    spent = await records.spend_month()
    paid_workers = [{**w, "spent": spent.get(w["slug"], 0.0)} for w in workers if w["cost_class"] == "paid"]
    confirmation = await records.paid_confirmation() if settings.allow_paid_workers else None
    return render(request, "settings.html", session, s=settings, confirmation=confirmation,
                  paid_workers=paid_workers, error=request.query_params.get("error"),
                  note=request.query_params.get("note"))


@router.post("/settings/{action}")
async def settings_action(request: Request, action: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    settings = request.app.state.settings
    records = request.app.state.records

    def back(message: str, key: str = "error") -> Response:
        return go(request, f"/settings?{key}={quote(message)}")

    if action == "paid-unlock":
        if not settings.allow_paid_workers:
            return back("allow_paid_workers is false in /srv/city/settings.toml: Paid workers stay locked.")
        if str(form.get("confirm", "")).strip() != CONFIRM_WORD:
            return back(f"Not unlocked: type {CONFIRM_WORD} in capitals to confirm.")
        await records.paid_confirm(session.admin_name)
        return back("Paid workers unlocked. Each one still needs i_accept_charges = true and a monthly cap"
                    " in its own file.", "note")
    if action == "paid-lock":
        await records.paid_lock()
        return back("Paid workers locked again.", "note")
    return Response("Not found", status_code=404)
