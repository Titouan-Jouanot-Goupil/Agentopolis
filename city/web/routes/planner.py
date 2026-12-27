"""The Planner page: a live terminal on the planner's Claude Code session.

The planner container runs ttyd on a unix socket in a volume shared only with
this container. The website proxies ttyd's page and its WebSocket after the
same checks as every page: an admin session, and for the WebSocket the same
origin too. Nothing else can reach ttyd.

ttyd's page carries its own inline script and style (xterm.js), so only
/planner/tty/ gets a CSP that allows them, and may be framed by our own pages.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import stat
from urllib.parse import urlsplit

import anyio
import httpx
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from city.auth.sessions import COOKIE_NAME
from city import audits
from city.web.pages import admin, checked_form, go, render
from city.web.i18n import tr

router = APIRouter()
log = logging.getLogger("city.web.planner")

TTY_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';"
           " img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'{ws}; worker-src 'self' blob:;"
           " frame-ancestors 'self'; base-uri 'none'; form-action 'none'; object-src 'none'")
HOST_RE = re.compile(r"[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?")
SESSION_RECHECK_SECONDS = 30
TTY_CONNECT_RETRY_SECONDS = 15


def tty_headers(request: Request) -> dict:
    """Headers for ttyd's page only. Not every browser lets connect-src 'self'
    cover wss://, so the page's own WebSocket origin is named as well."""
    host = request.headers.get("host", "")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    ws = ""
    if HOST_RE.fullmatch(host):
        ws = f" {'wss' if proto == 'https' else 'ws'}://{host}"
    return {"content-security-policy": TTY_CSP.format(ws=ws), "x-frame-options": "SAMEORIGIN",
            "cache-control": "no-store"}


def socket_path(conn) -> str:
    return conn.app.state.settings.planner_socket


def planner_up(path: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


# Terminal text sizes (xterm.js fontSize). ttyd's page reads its client options
# from its own URL query, so the iframe's URL picks the size; no script needed.
TEXT_SIZES = {"small": 11, "medium": 14, "large": 17}


def text_size(request: Request) -> str:
    """The size asked for in ?text=, else small on phones (a few more columns)."""
    asked = request.query_params.get("text", "")
    if asked in TEXT_SIZES:
        return asked
    return "small" if "Mobi" in request.headers.get("user-agent", "") else "medium"


@router.get("/planner", response_class=HTMLResponse)
async def planner_page(request: Request) -> Response:
    session = await admin(request)
    size = text_size(request)
    return render(request, "planner.html", session, up=planner_up(socket_path(request)),
                  text=size, sizes=list(TEXT_SIZES), font_size=TEXT_SIZES[size],
                  cache_buster=int(asyncio.get_running_loop().time() * 1000),
                  reviews=await request.app.state.records.reviews_recent(10), s=request.app.state.settings,
                  audit=audits.normalize(await request.app.state.records.state_get(audits.STATE_KEY)),
                  audit_last=(await request.app.state.records.state_get(audits.LAST_KEY) or {}).get("date"),
                  audit_areas=audits.AREA_LABELS, weekdays=audits.WEEKDAYS,
                  audit_errors=request.query_params.getlist("audit_error"),
                  audit_note=request.query_params.get("audit_note"))


@router.post("/planner/audit")
async def save_audit(request: Request) -> Response:
    """Audit days: the weekdays, time, areas, linked projects and budget floor (city/audits.py)."""
    session = await admin(request)
    form = await checked_form(request, session)
    settings, errors = audits.from_form(form)
    if errors:
        from urllib.parse import urlencode
        return go(request, "/planner?" + urlencode([("audit_error", e) for e in errors]) + "#audits")
    await request.app.state.records.state_set(audits.STATE_KEY, settings)
    note = tr("Audits saved.") if settings["enabled"] else tr("Audits are off.")
    return go(request, "/planner?audit_note=" + note.replace(" ", "+") + "#audits")


@router.get("/planner/tty")
async def tty_slash(request: Request) -> Response:
    await admin(request)
    return RedirectResponse(request.app.state.settings.base_path + "/planner/tty/", status_code=308)


@router.get("/planner/tty/{sub:path}")
async def tty_http(request: Request, sub: str) -> Response:
    """ttyd's page ("") and its token endpoint; nothing else."""
    await admin(request)
    if sub not in ("", "token"):
        return Response("Not found", status_code=404)
    try:
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=socket_path(request)),
                                     timeout=10) as client:
            upstream = await client.get(f"http://ttyd/{sub}", headers={"accept-encoding": "identity"})
    except httpx.HTTPError:
        return Response("The planner is not running: start it with docker compose up -d planner.",
                        status_code=503, media_type="text/plain", headers=tty_headers(request))
    media = upstream.headers.get("content-type", "text/html")
    content = upstream.content
    if sub == "" and upstream.status_code == 200:              # finger scrolling, here so that "Own tab" has it too
        base = request.app.state.settings.base_path
        content += f'<script src="{base}/static/terminal-scroll.js" defer></script>'.encode()
    return Response(content, status_code=upstream.status_code, media_type=media, headers=tty_headers(request))


def same_origin(conn) -> bool:
    origin = conn.headers.get("origin", "")
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and parts.netloc == conn.headers.get("host")


def refusal(conn, has_session: bool) -> str:
    """Why a terminal connection is refused, for the log (no cookie, no address)."""
    if not same_origin(conn):
        return (f"origin {conn.headers.get('origin', '(none)')[:200]!r} is not the page's host "
                f"{conn.headers.get('host', '(none)')[:200]!r}")
    return "" if has_session else "no admin session (signed out or expired)"


def browser_subprotocol(ws: WebSocket, upstream) -> str | None:
    """Select only a subprotocol both the browser offered and ttyd accepted."""
    offered = ws.scope.get("subprotocols") or []
    return next((protocol for protocol in offered if protocol == upstream.subprotocol), None)


async def connect_ttyd(path: str):
    """Wait briefly for ttyd to recreate its socket after a container restart."""
    from websockets.asyncio.client import unix_connect
    from websockets.exceptions import WebSocketException

    deadline = asyncio.get_running_loop().time() + TTY_CONNECT_RETRY_SECONDS
    last_error = None
    while True:
        try:
            return await unix_connect(path, "ws://ttyd/ws", subprotocols=["tty"], open_timeout=2,
                                      max_size=1 << 22, compression=None)
        except (OSError, WebSocketException, asyncio.TimeoutError) as exc:
            last_error = exc
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise last_error
            await asyncio.sleep(min(0.25, remaining))


async def _session(ws: WebSocket):
    state = ws.app.state
    return await state.sessions.load(ws.cookies.get(COOKIE_NAME), state.clock())


@router.websocket("/planner/tty/ws")
async def tty_ws(ws: WebSocket) -> None:
    from websockets.exceptions import ConnectionClosed

    session = await _session(ws) if same_origin(ws) else None
    if session is not None and getattr(session, "role", "admin") != "admin":
        session = None                           # a member never reaches the planner's terminal
    why = refusal(ws, session is not None)
    if why:
        log.warning("planner terminal refused: %s", why)
        await ws.close(code=1008)          # refused before the handshake: the browser sees a 403
        return
    try:
        upstream = await connect_ttyd(socket_path(ws))
    except Exception as exc:
        log.warning("planner terminal closed: ttyd unavailable after %ss (%s: %s)",
                    TTY_CONNECT_RETRY_SECONDS, type(exc).__name__, str(exc)[:200])
        await ws.close(code=1011, reason="Planner terminal unavailable; ttyd did not start")
        return
    log.info("planner terminal opened for %s", session.admin_name)
    await ws.accept(subprotocol=browser_subprotocol(ws, upstream))

    typed = asyncio.Event()

    async def browser_to_tty() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            data = msg.get("bytes")
            await upstream.send(data if data is not None else (msg.get("text") or ""))
            typed.set()

    async def tty_to_browser() -> None:
        with contextlib.suppress(ConnectionClosed):
            async for data in upstream:
                if isinstance(data, bytes):
                    await ws.send_bytes(data)
                else:
                    await ws.send_text(data)

    async def session_watch() -> None:
        """End the terminal when the admin signs out or the session expires. Typing
        counts as activity; a terminal left open untouched does not."""
        state = ws.app.state
        while True:
            await asyncio.sleep(SESSION_RECHECK_SECONDS)
            if typed.is_set():
                typed.clear()
                ok = await _session(ws) is not None
            else:
                ok = await state.sessions.alive(ws.cookies.get(COOKIE_NAME), state.clock())
            if not ok:
                return

    # One anyio task group: the first side to end stops the others, and a server
    # that cancels this handler (shutdown) cancels all three cleanly.
    ended: list[str] = []
    sides = ((browser_to_tty, "the browser closed it", "ttyd stopped taking input"),
             (tty_to_browser, "ttyd closed it", "the browser stopped taking output"),
             (session_watch, "the admin session ended", "the session check failed"))
    try:
        async with anyio.create_task_group() as tg:
            async def side(fn, done: str, failed: str) -> None:
                try:
                    await fn()
                    ended.append(done)
                except Exception as exc:  # noqa: BLE001 - one side failing ends the terminal
                    ended.append(f"{failed} ({type(exc).__name__})")
                tg.cancel_scope.cancel()

            for fn, done, failed in sides:
                tg.start_soon(side, fn, done, failed)
        log.info("planner terminal closed for %s: %s", session.admin_name, ", ".join(ended))
    finally:
        with anyio.move_on_after(5, shield=True):
            with contextlib.suppress(Exception):
                await upstream.close()
            with contextlib.suppress(Exception):
                await ws.close()
