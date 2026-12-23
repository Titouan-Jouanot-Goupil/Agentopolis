"""Website checks, every 6 hours.

Security headers and cookie flags as a visitor gets them (the public address
when public_url is set, else the web container), every route refused without
a session, nothing served outside the base path, TLS settings (testssl.sh, in
its own short-lived container) and every TCP port of the public address.
"""

from __future__ import annotations

import re
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

import httpx

from city.tester import health, scanners
from city.tester.run import WEB, TestRun

UA = "agentopolis-tester (website check)"
MIN_HSTS = 15_552_000           # 180 days
# Routes anyone may open: the login page (the base itself), the health check, assets.
PUBLIC_ROUTES = {"/guest", "/guest/readme", "/guest/help",          # the public demo: fixed, fictional data
                 "/", "/health", "/health/city", "/login", "/logout", "/language/{code}"}   # /health/city: for outside monitors (#12)
OUTSIDE = ("/", "/health", "/login", "/static/htmx.min.js", "/api/planner/jobs", "/admin", "/.env", "/server-status")
# What a refused request looks like: a redirect to the login page, or an error.
REFUSED = (301, 302, 303, 307, 308, 400, 401, 403, 404, 405, 422)


def header_findings(run: TestRun, headers: httpx.Headers, where: str) -> dict:
    h = {k.lower(): v for k, v in headers.items()}
    seen = {}
    hsts = h.get("strict-transport-security", "")
    m = re.search(r"max-age=(\d+)", hsts)
    if not hsts:
        run.find("header:strict-transport-security", "high", "Strict-Transport-Security header missing",
                 f"{where}: browsers may reach the city over plain HTTP.")
    elif not m or int(m.group(1)) < MIN_HSTS:
        run.find("header:strict-transport-security", "medium", "Strict-Transport-Security max-age is short",
                 f"{where}: {hsts}")
    csp = h.get("content-security-policy", "")
    if not csp:
        run.find("header:content-security-policy", "high", "Content-Security-Policy header missing", where)
    elif "frame-ancestors" not in csp:
        run.find("header:content-security-policy", "medium", "Content-Security-Policy has no frame-ancestors",
                 f"{where}: {csp[:300]}")
    if h.get("x-frame-options", "").upper() not in ("DENY", "SAMEORIGIN"):
        run.find("header:x-frame-options", "medium", "X-Frame-Options header missing",
                 f"{where}: the pages could be framed (clickjacking) by browsers that ignore CSP frame-ancestors.")
    if h.get("x-content-type-options", "").lower() != "nosniff":
        run.find("header:x-content-type-options", "medium", "X-Content-Type-Options: nosniff header missing",
                 f"{where}: browsers may guess content types.")
    if not h.get("referrer-policy"):
        run.find("header:referrer-policy", "low", "Referrer-Policy header missing", where)
    if not h.get("permissions-policy"):
        run.find("header:permissions-policy", "low", "Permissions-Policy header missing", where)
    server = h.get("server", "")
    if re.search(r"\d", server):
        run.find("header:server-version", "low", f"The Server header shows a version: {server[:80]}",
                 "nginx: server_tokens off;")
    for name in ("strict-transport-security", "content-security-policy", "x-frame-options",
                 "x-content-type-options", "referrer-policy", "permissions-policy"):
        seen[name] = name in h
    return seen


def cookie_findings(run: TestRun, headers: httpx.Headers, where: str, base_path: str, secure: bool) -> int:
    n = 0
    for raw in headers.get_list("set-cookie"):
        n += 1
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:  # noqa: BLE001 - a cookie Python cannot parse is worth a look
            run.find(f"cookie:{raw.split('=', 1)[0][:40]}", "medium", "A cookie could not be parsed", raw[:200])
            continue
        lower = raw.lower()
        for name, morsel in jar.items():
            problems = []
            if secure and not morsel["secure"]:
                problems.append("no Secure")
            if not morsel["httponly"]:
                problems.append("no HttpOnly")
            if "samesite=strict" not in lower and "samesite=lax" not in lower:
                problems.append("no SameSite")
            if not (morsel["path"] or "/").startswith(base_path):
                problems.append(f"Path {morsel['path'] or '/'} is outside {base_path}")
            if problems:
                run.find(f"cookie:{name}", "medium", f"Cookie {name}: {', '.join(problems)}", where)
    return n


def city_routes(base_path: str) -> list[tuple[str, str]]:
    """(method, path) of every route of the website, path parameters filled in."""
    from fastapi.routing import APIRoute, APIWebSocketRoute

    import importlib
    import pkgutil

    from city.web import routes

    out = []
    # Every module, found and not listed: a new page is checked from the day it ships.
    for module in (importlib.import_module(m.name) for m in pkgutil.iter_modules(routes.__path__, "city.web.routes.")):
        for route in module.router.routes:
            if isinstance(route, APIWebSocketRoute):
                continue
            if not isinstance(route, APIRoute):
                continue
            path = re.sub(r"\{[^}:]+:path\}", "x", route.path)
            path = re.sub(r"\{[^}]+\}", "1", path)
            for method in sorted(route.methods - {"HEAD"}):
                out.append((method, path))
    return sorted(set(out))


async def protected_findings(run: TestRun, client: httpx.AsyncClient, base_url: str, base_path: str,
                             where: str) -> int:
    """Every route without a session: refused, or the login page for the base."""
    checked = 0
    for method, path in city_routes(base_path):
        if path in PUBLIC_ROUTES:
            continue
        try:
            r = await client.request(method, base_url.rstrip("/") + path, data={} if method == "POST" else None)
        except httpx.HTTPError as exc:
            run.log(f"{method} {path}: {type(exc).__name__}")
            continue
        checked += 1
        login_redirect = r.status_code in (301, 302, 303, 307, 308) and \
            urlsplit(r.headers.get("location", "")).path.rstrip("/") in ("", base_path)
        if r.status_code not in REFUSED or (r.is_redirect and not login_redirect):
            run.find(f"auth:{method}:{path}", "critical", f"{method} {base_path}{path} answers without a session",
                     f"{where}: HTTP {r.status_code}, {len(r.content)} bytes.")
    return checked


async def outside_findings(run: TestRun, client: httpx.AsyncClient, origin: str, base_path: str) -> int:
    """The city serves nothing outside its base path (the web container, by its own address)."""
    for path in OUTSIDE:
        try:
            r = await client.get(origin + path)
        except httpx.HTTPError as exc:
            run.log(f"GET {path}: {type(exc).__name__}")
            continue
        if r.status_code != 404:
            run.find(f"outside:{path}", "high", f"The city answers {path} outside {base_path}",
                     f"HTTP {r.status_code}, {len(r.content)} bytes.")
    return len(OUTSIDE)


async def check(svc, run: TestRun, *, tls: bool = True, all_ports: bool = True) -> None:
    settings = svc.settings
    base_path = settings.base_path
    internal = WEB if WEB.endswith(base_path) else WEB.rstrip("/") + base_path
    origin = internal[: -len(base_path)]
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, headers={"User-Agent": UA}) as client:
        if settings.public_url:
            url, secure = settings.public_url, True
        else:
            url, secure = internal + "/", False
            run.log("public_url is not set: headers checked on the web container")
        r = await client.get(url)
        run.log(f"GET {url}: {r.status_code}")
        where = "the public site" if secure else "the web container"
        run.summary["headers"] = header_findings(run, r.headers, where)
        run.summary["cookies"] = cookie_findings(run, r.headers, where, base_path, secure)
        run.summary["routes_checked"] = await protected_findings(run, client, internal, base_path,
                                                                 "the web container")
        if settings.public_url:
            pub = settings.public_url.rstrip("/")
            for path in ("/planner/tty/", "/api/planner/jobs", "/security", "/status", "/preview/1/", "/live",
                         "/services/web"):
                try:
                    rp = await client.get(pub + path)
                except httpx.HTTPError as exc:
                    run.log(f"public {path}: {type(exc).__name__}")
                    continue
                if rp.status_code not in REFUSED:
                    run.find(f"auth:public:{path}", "critical", f"{base_path}{path} answers without a session",
                             f"the public site: HTTP {rp.status_code}")
        run.summary["outside_checked"] = await outside_findings(run, client, origin, base_path)
    if settings.public_url:
        if tls:
            run.summary["tls"] = await scanners.testssl(run, settings.public_url)
        if all_ports:
            run.summary["open_ports"] = await health.port_findings(run, settings.public_url,
                                                                   settings.expected_ports, range(1, 65536))
    run.log(f"{len(run.findings)} finding(s)")
