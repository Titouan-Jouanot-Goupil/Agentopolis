"""The website. Every page, route, asset and cookie lives under base_path.

The outer app knows only two things: base_path redirects to base_path + "/",
and the inner app is mounted at base_path. Anything else is a 404.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from city.auth.csrf import PreSessionCsrf
from city.auth.sessions import SessionManager
from city.auth.throttle import Throttle
from city.config import Settings
from city.store import Store
from city.news import latest
from city.version import version_text
from city.web import i18n, pages
from city.web.localtime import LocalTime, fmt_dt, fmt_time, utc_time
from city.web.help import HELP

log = logging.getLogger("city.web")
HERE = Path(__file__).parent

SECURITY_HEADERS = [
    (b"content-security-policy",
     b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"strict-transport-security", b"max-age=31536000"),
    (b"permissions-policy", b"camera=(), microphone=(self), geolocation=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
]


class SecurityHeaders:
    """Pure ASGI middleware, so streamed responses (SSE later) are not buffered."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                extra = [(k, v) for k, v in SECURITY_HEADERS if k not in present]
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        await self.app(scope, receive, send_with_headers)


def utcnow() -> datetime:
    return datetime.now(UTC)


def create_app(
    settings: Settings,
    store: Store,
    session_key: str,
    *,
    records=None,
    clock: Callable[[], datetime] = utcnow,
    on_startup: Callable | None = None,
    on_shutdown: Callable | None = None,
) -> ASGIApp:
    base = settings.base_path

    inner = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    inner.state.base_settings = settings
    inner.state.settings = settings
    inner.state.store = store
    inner.state.records = records        # city.records.Records: projects, jobs, workers
    inner.state.clock = clock
    inner.state.sessions = SessionManager(store, session_key, timedelta(hours=settings.session_idle_hours))
    inner.state.throttle = Throttle(
        store, settings.login_max_failures, timedelta(minutes=settings.login_lock_minutes)
    )
    inner.state.login_gate, inner.state.logins_waiting = asyncio.Semaphore(2), 0
    inner.state.live_cache_seconds = 0.0      # the server shares one reading of the city between viewers (city/cli.py)
    inner.state.csrf = PreSessionCsrf(session_key)
    # Signs the preview links (city.web.routes.city): derived, never the session key itself.
    inner.state.preview_key = hashlib.sha256(b"city-preview\0" + session_key.encode()).digest()
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["base_path"] = base
    templates.env.globals["city_version"] = version_text()     # shown to signed-in admins only
    templates.env.globals["news_version"] = latest()              # the menu's "something new" dot
    templates.env.globals["help_text"] = HELP.__getitem__        # an unknown key fails loudly
    i18n.install(templates.env)
    templates.env.filters["dt"] = fmt_dt
    templates.env.filters["hm"] = fmt_time
    templates.env.filters["utc_time"] = utc_time
    templates.env.filters["ago"] = pages.fmt_ago
    templates.env.filters["plain"] = pages.plain
    templates.env.filters["size"] = pages.fmt_size
    inner.state.templates = templates

    from city.web.routes import accounts, admin_notes, api, chat as chat_routes, city, guest, health, jobs, language, login, news, planner, projects, schedule, security, settings as settings_routes, status, usage, workers

    inner.include_router(guest.router)
    inner.include_router(health.router)
    inner.include_router(login.router)
    inner.include_router(language.router)
    if records is not None:
        inner.include_router(projects.router)
        inner.include_router(jobs.router)
        inner.include_router(workers.router)
        inner.include_router(settings_routes.router)
        inner.include_router(planner.router)
        inner.include_router(schedule.router)
        inner.include_router(news.router)
        inner.include_router(status.router)
        inner.include_router(usage.router)
        inner.include_router(admin_notes.router)
        inner.include_router(security.router)
        inner.include_router(api.router)
        inner.include_router(chat_routes.router)
        inner.include_router(accounts.router)
        inner.include_router(city.router)

    @inner.exception_handler(pages.LoginRequired)
    async def login_required(request: Request, _exc) -> Response:
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": base + "/"})
        return RedirectResponse(base + "/", status_code=303)

    @inner.exception_handler(pages.MembersOnlyChat)
    async def members_only_chat(request: Request, _exc) -> Response:
        if request.method == "GET" and not request.headers.get("hx-request"):
            return RedirectResponse(base + "/chat", status_code=303)
        return Response("Members can only use the chat.", status_code=403)

    @inner.exception_handler(api.ApiError)
    async def api_error(_request: Request, exc: api.ApiError) -> Response:
        return api.error_response(exc)

    @inner.exception_handler(pages.CsrfFailed)
    async def csrf_failed(_request: Request, _exc) -> Response:
        return Response("Invalid CSRF token. Reload the page and try again.", status_code=403)
    inner.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @inner.get("/sw.js", include_in_schema=False)
    async def service_worker() -> Response:
        return Response(
            (HERE / "static" / "sw.js").read_bytes(),
            media_type="text/javascript",
            headers={"Service-Worker-Allowed": base + "/"},
        )

    async def to_base(request: Request) -> RedirectResponse:
        target = base + "/"
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(target, status_code=308)

    @asynccontextmanager
    async def lifespan(_app):
        if on_startup:
            await on_startup()
        try:
            yield
        finally:
            if on_shutdown:
                await on_shutdown()

    outer = Starlette(
        routes=[Route(base, to_base, methods=["GET", "HEAD", "POST"]), Mount(base, app=LocalTime(i18n.Language(inner), lambda: inner.state.settings.display_timezone))],
        lifespan=lifespan,
    )
    outer.state.inner = inner
    return SecurityHeaders(outer)
