"""The website. Every page, route, asset and cookie lives under base_path.

The outer app knows only two things: base_path redirects to base_path + "/",
and the inner app is mounted at base_path. Anything else is a 404.
"""

from __future__ import annotations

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
from starlette.responses import RedirectResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from city.auth.csrf import PreSessionCsrf
from city.auth.sessions import SessionManager
from city.auth.throttle import Throttle
from city.config import Settings
from city.store import Store

log = logging.getLogger("city.web")
HERE = Path(__file__).parent

SECURITY_HEADERS = [
    (b"content-security-policy",
     b"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    (b"strict-transport-security", b"max-age=31536000"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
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
    clock: Callable[[], datetime] = utcnow,
    on_startup: Callable | None = None,
    on_shutdown: Callable | None = None,
) -> ASGIApp:
    base = settings.base_path

    inner = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    inner.state.settings = settings
    inner.state.store = store
    inner.state.clock = clock
    inner.state.sessions = SessionManager(store, session_key, timedelta(hours=settings.session_idle_hours))
    inner.state.throttle = Throttle(
        store, settings.login_max_failures, timedelta(minutes=settings.login_lock_minutes)
    )
    inner.state.csrf = PreSessionCsrf(session_key)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["base_path"] = base
    inner.state.templates = templates

    from city.web.routes import health, login

    inner.include_router(health.router)
    inner.include_router(login.router)
    inner.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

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
        routes=[Route(base, to_base, methods=["GET", "HEAD", "POST"]), Mount(base, app=inner)],
        lifespan=lifespan,
    )
    outer.state.inner = inner
    return SecurityHeaders(outer)
