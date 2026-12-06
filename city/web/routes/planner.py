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
import os
import re
import stat
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from city.auth.sessions import COOKIE_NAME
from city.web.pages import admin, render

router = APIRouter()

TTY_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';"
           " img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'{ws}; worker-src 'self' blob:;"
           " frame-ancestors 'self'; base-uri 'none'; form-action 'none'; object-src 'none'")
HOST_RE = re.compile(r"[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?")
SESSION_RECHECK_SECONDS = 30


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


@router.get("/planner", response_class=HTMLResponse)
async def planner_page(request: Request) -> Response:
    session = await admin(request)
    return render(request, "planner.html", session, up=planner_up(socket_path(request)))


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
    return Response(upstream.content, status_code=upstream.status_code, media_type=media, headers=tty_headers(request))


def same_origin(conn) -> bool:
    origin = conn.headers.get("origin", "")
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and parts.netloc == conn.headers.get("host")


async def _session(ws: WebSocket):
    state = ws.app.state
    return await state.sessions.load(ws.cookies.get(COOKIE_NAME), state.clock())


@router.websocket("/planner/tty/ws")
async def tty_ws(ws: WebSocket) -> None:
    from websockets.asyncio.client import unix_connect
    from websockets.exceptions import ConnectionClosed, WebSocketException

    if not same_origin(ws) or await _session(ws) is None:
        await ws.close(code=1008)          # refused before the handshake: the browser sees a 403
        return
    try:
        upstream = await unix_connect(socket_path(ws), "ws://ttyd/ws", subprotocols=["tty"], open_timeout=10,
                                      max_size=1 << 22, compression=None)
    except (OSError, WebSocketException, asyncio.TimeoutError):
        await ws.close(code=1011)
        return
    wanted = ws.scope.get("subprotocols") or []
    await ws.accept(subprotocol="tty" if "tty" in wanted else None)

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

    tasks = [asyncio.create_task(t()) for t in (browser_to_tty, tty_to_browser, session_watch)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            await upstream.close()
        with contextlib.suppress(Exception):
            await ws.close()
