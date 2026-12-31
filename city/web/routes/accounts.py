"""Accounts: every admin and member, for admins. Only members can be removed here.

Admins are created, changed and deleted only from the CLI (`city admin ...`): no web route
touches an admin account. Removing a member deletes the account, its sessions (signed out at
once: sessions are deleted with their account) and its chat messages. For each member, the
admins choose which workers may answer their questions (records.job_claim keeps to it).
"""

from __future__ import annotations

import logging

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city import chat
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
    records = request.app.state.records
    workers = [{"slug": w["slug"], "name": w["name"], "off": w["status"] == "disabled",
                "last": (w.get("config") or {}).get("only_during") == "audit"}
               for w in chat.answerers(await records.workers_list(include_removed=False))]
    members = [{"name": a.name, "refused": (await records.chat_choices(a.id))[0]} for a in await store.admin_list()
               if getattr(a, "role", "admin") == "member"]
    return render(request, "accounts.html", session, accounts=accounts, members=members, workers=workers,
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


@router.post("/accounts/member-workers")
async def member_workers(request: Request) -> Response:
    """Which workers may answer one member: the unticked boxes of the form are refused."""
    session = await admin(request)
    form = await checked_form(request, session)
    records = request.app.state.records
    name = str(form.get("name", "")).strip()
    account = await request.app.state.store.admin_get(name) if name else None
    if account is None or getattr(account, "role", "admin") != "member":
        return go(request, "/accounts?error=" + quote(tr("No such member.")))
    known = {w["slug"] for w in chat.answerers(await records.workers_list(include_removed=False))}
    before, _ = await records.chat_choices(account.id)
    refused = chat.left_out(before, set(form.getlist("shown")), set(form.getlist("workers")), known)
    if not await records.chat_refuse(account.id, refused):          # removed meanwhile
        return go(request, "/accounts?error=" + quote(tr("No such member.")))
    log.info("the workers that may answer member %s were set by %s", name, session.admin_name)
    return go(request, "/accounts?note=" + quote(tr("Saved who may answer {name}.", name=name)) + "#answers")
