"""Accounts: every admin and member, for admins. Only members can be removed here.

Admins are created, changed and deleted only from the CLI (`city admin ...`): no web route
touches an admin account. Removing a member deletes the account, its sessions (signed out at
once: sessions are deleted with their account) and its chat messages.
"""

from __future__ import annotations

import logging

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.web.pages import admin, checked_form, go, render
from city.web.i18n import tr

router = APIRouter()
log = logging.getLogger("city.accounts")


@router.get("/accounts", response_class=HTMLResponse)
async def accounts_page(request: Request) -> Response:
    session = await admin(request)
    store = request.app.state.store
    activity = await store.account_activity()
    accounts = [{"name": a.name, "role": getattr(a, "role", "admin"), "created_at": a.created_at,
                 **activity.get(a.id, {"sessions": 0, "last_seen": None})} for a in await store.admin_list()]
    return render(request, "accounts.html", session, accounts=accounts,
                  note=request.query_params.get("note", "")[:200], error=request.query_params.get("error", "")[:200])


@router.post("/accounts/remove-member")
async def remove_member(request: Request) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    store = request.app.state.store
    name = str(form.get("name", "")).strip()
    account = await store.admin_get(name) if name else None
    if account is None:
        return go(request, "/accounts?error=" + quote(tr("No such account.")))
    if getattr(account, "role", "admin") != "member":          # admins: only from the CLI
        return go(request, "/accounts?error=" + quote(tr("Admins are removed only from the CLI.")))
    if str(form.get("confirm", "")).strip() != name:
        return go(request, "/accounts?error=" + quote(tr("Type the member's name to confirm.")))
    await store.admin_delete(name)
    log.warning("member %s removed by %s", name, session.admin_name)
    return go(request, "/accounts?note=" + quote(tr("Member {name} removed and signed out.", name=name)))
