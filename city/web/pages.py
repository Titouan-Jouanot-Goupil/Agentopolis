"""Helpers for signed-in pages: the session check, CSRF on every form, rendering."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from city.adapters.common import strip_ansi
from city.auth.csrf import FORM_FIELD, HEADER, session_token_valid
from city.store import Session
from city.web.i18n import tr


class MembersOnlyChat(Exception):
    """A member asked for anything but the chat page."""


class LoginRequired(Exception):
    pass


class CsrfFailed(Exception):
    pass


async def admin(request: Request) -> Session:
    """An admin's session, for every page and action except the chat. A member is refused."""
    from city.web.routes.login import current_session

    session = await current_session(request)
    if session is None:
        raise LoginRequired()
    if getattr(session, "role", "admin") != "admin":
        raise MembersOnlyChat()
    return session


async def signed_in(request: Request) -> Session:
    """Any signed-in person, admin or member: only the chat page uses this."""
    from city.web.routes.login import current_session

    session = await current_session(request)
    if session is None:
        raise LoginRequired()
    return session


async def checked_form(request: Request, session: Session):
    form = await request.form()
    token = str(form.get(FORM_FIELD, "")) or request.headers.get(HEADER, "")
    if not session_token_valid(session.csrf, token):
        raise CsrfFailed()
    return form


def render(request: Request, template: str, session: Session, status: int = 200, **ctx) -> HTMLResponse:
    resp = request.app.state.templates.TemplateResponse(
        request, template, {"admin": session.admin_name, "role": getattr(session, "role", "admin"),
                            "csrf": session.csrf, **ctx}, status_code=status
    )
    resp.headers["cache-control"] = "no-store"
    return resp


def local_next(request: Request, value: object) -> str | None:
    """A `next` form value as a path under the base path (without it), or None if it is not one."""
    if not isinstance(value, str) or not value:
        return None
    base = request.app.state.settings.base_path
    if not value.startswith(base + "/") or value.startswith(base + "//"):
        return None
    if "\\" in value or any(ord(c) < 32 for c in value) or "://" in value:
        return None
    return value[len(base):]


def go(request: Request, path: str) -> Response:
    """Redirect after a form; for htmx requests, ask htmx to navigate."""
    url = request.app.state.settings.base_path + path
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


def fmt_dt(value: datetime | None) -> str:
    if not value:
        return ""
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def plain(text: object) -> str:
    """Log text without terminal colors or control characters (older rows still have them)."""
    return strip_ansi(str(text)) if text else ""


def fmt_size(n: float | None) -> str:
    """Bytes in binary units, as df -h counts them."""
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(n) < 1024:
            return f"{n:.0f} {unit}" if unit in ("B", "KiB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def fmt_ago(value: datetime | None) -> str:
    if not value:
        return ""
    s = int((datetime.now(UTC) - value).total_seconds())
    if s < 0:
        s = -s
        return tr("in {n} min", n=s // 60) if s >= 60 else tr("in {n} s", n=s)
    if s < 60:
        return tr("{n} s ago", n=s)
    if s < 3600:
        return tr("{n} min ago", n=s // 60)
    if s < 86400:
        return tr("{n} h ago", n=s // 3600)
    return tr("{n} d ago", n=s // 86400)
