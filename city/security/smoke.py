"""Smoke tests of a running website: run inside the throwaway stack by the new
image itself (`city-security smoke http://web:3032/city`), and by the security
service right after it replaces the live web container.

Standard library only, so any city image can run it.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

HEADERS = ("content-security-policy", "x-content-type-options", "x-frame-options", "referrer-policy")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def fetch(url: str, timeout: float = 10) -> tuple[int, dict, bytes]:
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "city-smoke"}), timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(200_000)
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read(200_000)


def checks(base: str) -> list[tuple[str, bool, str]]:
    """[(check, passed, detail)] against base, e.g. http://web:3032/city."""
    base = base.rstrip("/")
    path = "/" + base.split("://", 1)[-1].split("/", 1)[-1] if base.count("/") > 2 else ""
    out: list[tuple[str, bool, str]] = []

    def check(name: str, fn) -> None:
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a failed check, not a crash
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        out.append((name, bool(ok), str(detail)[:300]))

    def health():
        code, _, body = fetch(base + "/health")
        data = json.loads(body or b"{}")
        return code == 200 and data.get("status") == "ok" and data.get("db") == "ok", f"{code} {data}"

    def redirect():
        code, headers, _ = fetch(base)
        return code in (301, 307, 308) and headers.get("location", "").endswith(path + "/"), \
            f"{code} -> {headers.get('location')}"

    def login():
        code, headers, body = fetch(base + "/login")
        if code == 303:                 # signed-out visitors may land on / with the form
            code, headers, body = fetch(base + "/")
        text = body.decode("utf-8", "replace")
        missing = [h for h in HEADERS if h not in headers]
        ok = code == 200 and "<form" in text and 'type="password"' in text and not missing
        return ok, f"{code}" + (f", missing headers: {', '.join(missing)}" if missing else "")

    def static():
        code, headers, body = fetch(base + "/static/htmx.min.js")
        return code == 200 and len(body) > 1000, f"{code}, {len(body)} bytes"

    check("health answers and reaches the database", health)
    check(f"{path or '/'} redirects to {path}/", redirect)
    check("the login page renders with its security headers", login)
    check("static files are served", static)
    return out


def main(base: str) -> int:
    failed = 0
    for name, ok, detail in checks(base):
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
        failed += not ok
    return 1 if failed else 0
