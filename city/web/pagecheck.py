"""The website checks its own pages: every GET page, signed in, must not fail.

Every PAGE_CHECK_MINUTES the website requests each of its GET pages in-process
(httpx over ASGI, no network), with a session it creates for an admin and
deletes right after. Path parameters get sample values from the database (the
newest job, project, run...). Answers of 500 and more, and exceptions, are
failures; the result goes to city_state "page_check". The tester's health check
turns failures into findings and reports a page check that stopped reporting.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime

import httpx

from city.auth.sessions import COOKIE_NAME

log = logging.getLogger("city.pagecheck")
STATE_KEY = "page_check"
PAGE_CHECK_MINUTES = 15
# Not pages: files, streams, the terminal, the planner API, sign-in and out.
SKIP = re.compile(r"^/(static|api|preview|planner/tty)(/|$)|^/(logout|login|sw\.js|manifest\.webmanifest|health.*)$")


async def samples(records) -> dict[str, str]:
    """A value for each path parameter, from the newest rows."""
    row = await records._one(
        "SELECT (SELECT id FROM jobs ORDER BY id DESC LIMIT 1) AS job_id,"
        " (SELECT id FROM projects ORDER BY id LIMIT 1) AS project_id,"
        " (SELECT slug FROM workers WHERE status <> 'removed' ORDER BY id LIMIT 1) AS slug,"
        " (SELECT id FROM patch_runs ORDER BY id DESC LIMIT 1) AS patch_run,"
        " (SELECT id FROM test_runs ORDER BY id DESC LIMIT 1) AS test_run,"
        " (SELECT id FROM security_tasks ORDER BY id DESC LIMIT 1) AS task_id") or {}
    return {k: str(v) for k, v in row.items() if v is not None}


def fill(path: str, values: dict[str, str]) -> str | None:
    """The path with its parameters filled in, or None when one has no sample."""
    def value(match: re.Match) -> str:
        name = match.group(1).split(":")[0]
        if name == "run_id":
            name = "test_run" if path.startswith("/security/tests") else "patch_run"
        if name == "name":
            return "web"
        if name not in values:
            raise KeyError(name)
        return values[name]
    try:
        return re.sub(r"\{([^}]+)\}", value, path)
    except KeyError:
        return None


def page_paths(inner) -> list[str]:
    """Every GET page of the website: the routers of city/web/routes/* (FastAPI wraps
    included routers, so they are read from their modules) and the app's own routes."""
    import importlib
    import pkgutil

    import city.web.routes as package

    routes = [r for r in inner.routes if getattr(r, "path", None)]
    for info in pkgutil.iter_modules(package.__path__):
        router = getattr(importlib.import_module(f"{package.__name__}.{info.name}"), "router", None)
        routes.extend(getattr(router, "routes", []) if router else [])
    out = set()
    for route in routes:
        path = getattr(route, "path", "")
        if "GET" in (getattr(route, "methods", None) or set()) and path and not SKIP.search(path):
            out.add(path)
    return sorted(out)


async def an_admin(store):
    """The oldest admin account; a member would only be sent to the chat."""
    return next((a for a in await store.admin_list() if getattr(a, "role", "admin") == "admin"), None)


async def check_pages(app, inner, now: datetime | None = None) -> dict:
    """Request every page once, signed in; returns {"at", "checked", "skipped", "failures"}."""
    now = now or inner.state.clock()
    store, records, sessions = inner.state.store, inner.state.records, inner.state.sessions
    base = inner.state.settings.base_path
    person = await an_admin(store)
    result = {"at": now.isoformat(), "checked": 0, "skipped": [], "failures": []}
    if person is None:
        result["skipped"].append("no admin to sign in as")
        return result
    values = await samples(records)
    token = await sessions.create(person.id, now)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1",
                                     cookies={COOKIE_NAME: token}, timeout=30) as client:
            for path in page_paths(inner):
                url = fill(path, values)
                if url is None:
                    result["skipped"].append(path)
                    continue
                result["checked"] += 1
                try:
                    r = await client.get(base + url)
                    sent_away = r.status_code == 303 and r.headers.get("location") in (base + "/", base + "/chat")
                    if r.status_code >= 500 or sent_away:         # signed out, or taken for a member
                        result["failures"].append({"path": url, "status": r.status_code})
                except Exception as exc:          # noqa: BLE001 - a page that raises is a failure
                    result["failures"].append({"path": url, "status": 0, "error": f"{type(exc).__name__}: {exc}"[:300]})
    finally:
        await store.session_delete(sessions.token_hash(token))
    return result


async def snapshot(app, inner, now: datetime | None = None) -> dict:
    """The HTML of every whole page, signed in, and of the sign-in page: {"base", "pages":
    [{"name", "html"}]}. For the layout check, whose browser gets no session."""
    now = now or inner.state.clock()
    store, records, sessions = inner.state.store, inner.state.records, inner.state.sessions
    base = inner.state.settings.base_path
    person, values, pages = await an_admin(store), await samples(records), []
    if person is None:
        return {"base": base, "pages": []}
    token = await sessions.create(person.id, now)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
                                     cookies={COOKIE_NAME: token}, timeout=30) as client:
            banner = (await client.get(base + "/banner", headers={"HX-Request": "true"})).text
            for path in page_paths(inner):
                url = fill(path, values)
                r = await client.get(base + url) if url else None
                if r is not None and r.status_code == 200 and "<html" in r.text[:200]:
                    html = re.sub(r'<div id="banner"[^>]*></div>', lambda _: banner, r.text)
                    pages.append({"name": path, "html": html})
    finally:
        await store.session_delete(sessions.token_hash(token))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as visitor:
        pages.append({"name": "sign-in", "html": (await visitor.get(base + "/")).text})
    return {"base": base, "pages": pages}


async def snapshot_loop(app, inner, seconds: int = 10) -> None:
    """Hands the pages over when the tester asks (city/tester/layout.py)."""
    records = inner.state.records
    while True:
        await asyncio.sleep(seconds)
        try:
            if await records.state_get("layout_request") and not await records.state_get("layout_pages"):
                await records.state_set("layout_pages", await snapshot(app, inner))
        except Exception:                         # noqa: BLE001 - never stops the website
            log.exception("page snapshot failed")


async def loop(app, inner, minutes: int = PAGE_CHECK_MINUTES) -> None:
    """The website's background page check (started by the web server)."""
    await asyncio.sleep(60)
    while True:
        try:
            result = await check_pages(app, inner)
            await inner.state.records.state_set(STATE_KEY, result)
            if result["failures"]:
                log.warning("page check: %d failing page(s): %s", len(result["failures"]),
                            ", ".join(f"{f['path']} ({f['status']})" for f in result["failures"]))
        except Exception:                         # noqa: BLE001 - never stops the website
            log.exception("page check failed")
        await asyncio.sleep(minutes * 60)
