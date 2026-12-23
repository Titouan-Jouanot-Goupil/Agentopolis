"""The chat page: the only page a member sees. Admins can use it too.

Questions become report-only jobs that the workers answer (city/chat.py); nothing here can
change the city: the only writes are the person's own messages and their chat jobs.
"""

from __future__ import annotations

from urllib.parse import quote_plus

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city import chat, chatguard
from city.web.i18n import tr
from city.web.pages import checked_form, go, render, signed_in

router = APIRouter()


async def _context(request: Request, session) -> dict:
    records = request.app.state.records
    messages, waiting = await records.chat_list(session.admin_id), await records.chat_open_count(session.admin_id)
    return {"messages": messages, "open": waiting,
            "seen": f"{messages[-1]['id'] if messages else 0}-{waiting}",
            "max_open": chat.MAX_OPEN, "max_len": chat.MAX_LEN,
            "error": request.query_params.get("error", "")[:200]}


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request) -> Response:
    session = await signed_in(request)
    return render(request, "chat.html", session, **await _context(request, session))


@router.get("/chat/live", response_class=HTMLResponse)
async def chat_live(request: Request) -> Response:
    session = await signed_in(request)
    ctx = await _context(request, session)
    if request.query_params.get("seen") == ctx["seen"]:
        return Response(status_code=204)          # nothing new: the page, and a screen reader, stay as they are
    return render(request, "partials/chat_messages.html", session, **ctx)


@router.post("/chat")
async def chat_ask(request: Request) -> Response:
    session = await signed_in(request)
    form = await checked_form(request, session)
    records, settings = request.app.state.records, request.app.state.settings
    text = str(form.get("message", "")).strip()
    if not text:
        return go(request, "/chat?error=" + quote_plus(tr("Write a question first.")))
    if len(text) > chat.MAX_LEN:
        return go(request, "/chat?error=" + quote_plus(tr("At most {n} characters.", n=chat.MAX_LEN)))
    if await records.chat_open_count(session.admin_id) >= chat.MAX_OPEN:
        return go(request, "/chat?error=" + quote_plus(tr("Wait for an answer: at most {n} questions at once.", n=chat.MAX_OPEN)))
    history = await records.chat_list(session.admin_id, chat.HISTORY)
    project_id = await chat.ensure_project(records, settings)
    message_id = await records.chat_add(session.admin_id, "you", text)
    fields = chat.job_fields(text, history)
    job_id = await records.job_create(project_id, fields["title"], fields["goal"], fields["context"],
                                      fields["done_criteria"], capability="research", priority=20, kind="chat",
                                      pre_review={"canary": chatguard.new_canary()})     # planted in its container
    await records.chat_set_job(message_id, job_id)
    return go(request, "/chat#latest")
