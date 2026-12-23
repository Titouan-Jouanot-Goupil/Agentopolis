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
    answering = sum(m["author"] == "you" and m["job_status"] == "claimed" for m in messages)
    return {"messages": messages, "open": waiting,
            "seen": f"{messages[-1]['id'] if messages else 0}-{waiting}-{answering}",
            "max_open": chat.MAX_OPEN, "max_len": chat.MAX_LEN,
            "error": request.query_params.get("error", "")[:200]}


async def _answerers(records, admin_id: int) -> tuple[list[dict], set[str]]:
    """(the workers the admins let answer this person, the ones the person leaves out)."""
    refused, skipped = await records.chat_choices(admin_id)
    return [w for w in chat.answerers(await records.workers_list(include_removed=False))
            if w["slug"] not in refused], skipped


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request) -> Response:
    session = await signed_in(request)
    workers, skipped = await _answerers(request.app.state.records, session.admin_id)
    return render(request, "chat.html", session, workers=workers, skipped=skipped,
                  note=request.query_params.get("note", "")[:200], **await _context(request, session))


@router.post("/chat/workers")
async def chat_workers(request: Request) -> Response:
    """The person's own choice among the workers the admins allow them."""
    session = await signed_in(request)
    form = await checked_form(request, session)
    records = request.app.state.records
    workers, skipped = await _answerers(records, session.admin_id)
    allowed = {w["slug"] for w in workers}
    skip = chat.left_out(skipped, set(form.getlist("shown")), set(form.getlist("workers")), allowed)
    if allowed <= skip:
        return go(request, "/chat?error=" + quote_plus(tr("Keep at least one worker.")))
    if not await records.chat_skip(session.admin_id, skip):
        return go(request, "/chat?error=" + quote_plus(tr("This could not be saved: try again.")))
    return go(request, "/chat?note=" + quote_plus(tr("Saved who answers you.")))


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
    workers, skipped = await _answerers(records, session.admin_id)
    if not workers and chat.answerers(await records.workers_list(include_removed=False)):
        return go(request, "/chat?error=" + quote_plus(tr("No worker may answer your questions for now: ask an admin.")))
    if workers and {w["slug"] for w in workers} <= skipped:
        return go(request, "/chat?error=" + quote_plus(tr("Tick at least one worker below, so that someone can answer.")))
    history = await records.chat_list(session.admin_id, chat.HISTORY)
    project_id = await chat.ensure_project(records, settings)
    message_id = await records.chat_add(session.admin_id, "you", text)
    fields = chat.job_fields(text, history)
    job_id = await records.job_create(project_id, fields["title"], fields["goal"], fields["context"],
                                      fields["done_criteria"], capability=chat.CAPABILITY, priority=20, kind="chat",
                                      pre_review={"canary": chatguard.new_canary(),      # planted in its container
                                                  "asker": session.admin_id})            # whose list of workers applies
    await records.chat_set_job(message_id, job_id)
    return go(request, "/chat#latest")
