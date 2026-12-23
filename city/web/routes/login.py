"""Login page, home page and logout. There is no sign-up route: admins are
created only from the CLI (city admin create)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from city.auth import passwords
from city.auth.csrf import FORM_FIELD, PRE_COOKIE_NAME, session_token_valid
from city.auth.sessions import COOKIE_NAME
from city.store import Session
from city.web.pages import render
from city.web.i18n import tr

router = APIRouter()

MAX_NAME = 64
MAX_PASSWORD = 1024
MAX_WAITING = 20


def client_ip(request: Request) -> str:
    """nginx overwrites X-Real-IP with the real client address; only nginx can
    reach the published port, which is bound to 127.0.0.1."""
    ip = request.headers.get("x-real-ip", "").strip()
    if ip and len(ip) <= 45:
        return ip
    return request.client.host if request.client else "unknown"


def _cookie_args(request: Request) -> dict:
    return dict(httponly=True, secure=True, samesite="strict", path=request.app.state.settings.base_path)


async def current_session(request: Request) -> Session | None:
    """htmx's own GETs are the pages' refreshes: they do not keep a session alive."""
    state = request.app.state
    refresh = request.method == "GET" and "hx-request" in request.headers
    return await state.sessions.load(request.cookies.get(COOKIE_NAME), state.clock(), active=not refresh)


def _login_page(request: Request, *, error: str | None = None, name: str = "", status: int = 200) -> Response:
    token = request.app.state.csrf.new()
    resp = request.app.state.templates.TemplateResponse(
        request, "login.html", {"csrf": token, "error": error, "name": name}, status_code=status
    )
    resp.set_cookie(PRE_COOKIE_NAME, token, **_cookie_args(request))
    resp.headers["cache-control"] = "no-store"
    return resp


def _home(request: Request) -> RedirectResponse:
    return RedirectResponse(request.app.state.settings.base_path + "/", status_code=303)


@router.get("/", response_class=HTMLResponse)
async def index(request: Request) -> Response:
    session = await current_session(request)
    if session is None:
        return _login_page(request)
    from city.web.routes.city import home_context

    return render(request, "home.html", session, **await home_context(request, session))


@router.get("/login")
async def login_get(request: Request) -> RedirectResponse:
    return _home(request)


@router.post("/login")
async def login_post(request: Request) -> Response:
    state = request.app.state
    form = await request.form()
    name = str(form.get("name", "")).strip()[:MAX_NAME]
    password = str(form.get("password", ""))
    if not state.csrf.valid(request.cookies.get(PRE_COOKIE_NAME), str(form.get(FORM_FIELD, ""))):
        return _login_page(request, error="Your form expired. Please try again.", name=name, status=403)

    # A password check takes 64 MiB: a few at a time, in order, and the lock is checked in the
    # same turn, so a burst of guesses neither fills the memory nor slips past the lock.
    if state.logins_waiting >= MAX_WAITING:
        return _login_page(request, error=tr("Too many sign-ins at once. Try again in a moment."), name=name, status=503)
    state.logins_waiting += 1
    try:
        async with state.login_gate:
            return await _check_login(request, name, password)
    finally:
        state.logins_waiting -= 1


async def _check_login(request: Request, name: str, password: str) -> Response:
    state = request.app.state
    now = state.clock()
    ip = client_ip(request)
    if await state.throttle.is_locked(name, ip, now):
        await state.throttle.record(name, ip, "locked", now)
        minutes = state.settings.login_lock_minutes
        return _login_page(
            request, error=tr("Too many failed attempts. Try again in {n} minutes.", n=minutes), name=name, status=429
        )

    admin = await state.store.admin_get(name) if name else None
    if admin is None or len(password) > MAX_PASSWORD:
        await run_in_threadpool(passwords.verify_dummy, password[:MAX_PASSWORD])
        ok = False
    else:
        ok = await run_in_threadpool(passwords.verify_password, admin.password_hash, password)

    if not ok:
        await state.throttle.record(name, ip, "bad", now)
        return _login_page(request, error="Wrong name or password.", name=name, status=401)

    await state.throttle.record(name, ip, "ok", now)
    token = await state.sessions.create(admin.id, now)
    resp = _home(request)
    resp.set_cookie(COOKIE_NAME, token, **_cookie_args(request))
    resp.delete_cookie(PRE_COOKIE_NAME, **_cookie_args(request))
    return resp


@router.post("/logout")
async def logout(request: Request) -> Response:
    session = await current_session(request)
    form = await request.form()
    if session is None:
        return _home(request)
    if not session_token_valid(session.csrf, str(form.get(FORM_FIELD, ""))):
        return Response("Invalid CSRF token", status_code=403)
    await request.app.state.sessions.destroy(request.cookies.get(COOKIE_NAME))
    resp = _home(request)
    resp.delete_cookie(COOKIE_NAME, **_cookie_args(request))
    return resp
