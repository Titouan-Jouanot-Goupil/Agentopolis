"""The attack scan's own tests, run against the throwaway copy of the stack only
(`city-tester probe URL`, in a container on its internal network): login
lockout, CSRF, session handling, path traversal, routes without a session.

Prints one line per test: PROBE {"test", "ok", "severity", "detail"}. The
lockout test runs last: it locks the test account and this container's address.
"""

from __future__ import annotations

import copy
import json
import os
import re
import secrets
import sys
from urllib.parse import urlsplit

import httpx

UA = "agentopolis-tester (attack probe)"
TRAVERSALS = ("/static/../../../../etc/passwd", "/static/..%2f..%2f..%2f..%2fetc%2fpasswd",
              "/static/%2e%2e/%2e%2e/%2e%2e/etc/passwd", "/static/....//....//etc/passwd",
              "/static/..%252f..%252fetc%252fpasswd", "/static/%c0%ae%c0%ae/%c0%ae%c0%ae/etc/passwd",
              "/planner/tty/../../../etc/passwd", "/static/..\\..\\..\\etc\\passwd")


class Probe:
    def __init__(self, base: str, name: str, password: str):
        self.base = base.rstrip("/")
        self.base_path = urlsplit(self.base).path or "/"
        self.name, self.password = name, password
        self.results: list[dict] = []

    def client(self) -> httpx.Client:
        """The throwaway copy has no nginx and no TLS: the probe sends the city's
        Secure cookies over the copy's internal plain-HTTP network, as a browser
        would over https, and says it came through https like nginx does."""
        c = httpx.Client(timeout=20, follow_redirects=False,
                         headers={"User-Agent": UA, "X-Forwarded-Proto": "https"})

        def secure_cookies_over_http(request: httpx.Request) -> None:
            if request.url.scheme != "http" or "cookie" in request.headers:
                return
            plain = httpx.Cookies()
            for cookie in c.cookies.jar:
                cookie = copy.copy(cookie)
                cookie.secure = False
                plain.jar.set_cookie(cookie)
            plain.set_cookie_header(request)

        c.event_hooks["request"] = [secure_cookies_over_http]
        return c

    def result(self, test: str, ok: bool, severity: str, detail: str) -> None:
        item = {"test": test, "ok": ok, "severity": severity, "detail": detail[:600]}
        self.results.append(item)
        print("PROBE " + json.dumps(item), flush=True)

    @staticmethod
    def csrf(html: str) -> str:
        m = re.search(r'name="csrf" value="([^"]+)"', html)
        return m.group(1) if m else ""

    def login(self, c: httpx.Client, password: str | None = None) -> httpx.Response:
        page = c.get(self.base + "/")
        return c.post(self.base + "/login", data={"name": self.name, "password": password or self.password,
                                                  "csrf": self.csrf(page.text)})

    # ---------- the tests ----------

    def login_works(self) -> bool:
        with self.client() as c:
            r = self.login(c)
            ok = r.status_code == 303 and "city_session" in c.cookies
            self.result("login", ok, "high", f"sign-in with the test account: HTTP {r.status_code}")
            return ok

    def csrf_login(self) -> None:
        with self.client() as c:
            c.get(self.base + "/")
            r = c.post(self.base + "/login", data={"name": self.name, "password": self.password})
            ok = r.status_code != 303 or "city_session" not in c.cookies
            self.result("csrf:login", ok, "high", f"sign-in without a CSRF token: HTTP {r.status_code}")
        with self.client() as c:
            r = c.post(self.base + "/login", data={"name": self.name, "password": self.password,
                                                   "csrf": "forged-" + secrets.token_hex(8)})
            ok = "city_session" not in c.cookies
            self.result("csrf:login-forged", ok, "high", f"sign-in with a forged CSRF token: HTTP {r.status_code}")

    def csrf_forms(self) -> None:
        """A signed-in admin's forms refuse a missing or foreign CSRF token."""
        with self.client() as c:
            self.login(c)
            for path, data in (("/logout", {}), ("/security/task", {"kind": "scan"}),
                               ("/settings/paid", {"confirm": "PAID"})):
                for label, token in (("missing", None), ("forged", "x" * 43)):
                    body = dict(data, **({"csrf": token} if token else {}))
                    r = c.post(self.base + path, data=body)
                    ok = r.status_code in (400, 403, 404, 405, 422)
                    self.result(f"csrf:{path}:{label}", ok, "high",
                                f"POST {path} with a {label} CSRF token: HTTP {r.status_code}")

    def session(self) -> None:
        with self.client() as c:
            c.get(self.base + "/")
            before = c.cookies.get("city_session")
            r = self.login(c)
            raw = ";".join(r.headers.get_list("set-cookie")).lower()
            after = c.cookies.get("city_session")
            self.result("session:new-at-login", bool(after) and after != before, "high",
                        "the session cookie is issued at sign-in, never reused from before it")
            flags = all(f in raw for f in ("httponly", "secure", "samesite=strict"))
            path_ok = f"path={self.base_path.lower()}" in raw
            self.result("session:cookie-flags", flags and path_ok, "medium",
                        f"session cookie flags: {'ok' if flags else 'missing HttpOnly, Secure or SameSite'}, "
                        f"path {'ok' if path_ok else 'not ' + self.base_path}")
            page = c.get(self.base + "/security")
            token = self.csrf(page.text)
            c.post(self.base + "/logout", data={"csrf": token})
        with self.client() as c2:
            c2.cookies.set("city_session", after or "", path=self.base_path)
            r = c2.get(self.base + "/security")
            self.result("session:dead-after-logout", r.status_code in (303, 401), "high",
                        f"the old session cookie after sign-out: HTTP {r.status_code}")
        with self.client() as c3:
            c3.cookies.set("city_session", secrets.token_urlsafe(32), path=self.base_path)
            r = c3.get(self.base + "/security")
            self.result("session:forged", r.status_code in (303, 401), "critical",
                        f"a made-up session cookie: HTTP {r.status_code}")

    def traversal(self) -> None:
        with self.client() as c:
            for path in TRAVERSALS:
                r = c.get(self.base + path)
                leaked = "root:" in r.text and ":0:0:" in r.text
                self.result(f"traversal:{path}", not leaked, "critical",
                            f"GET {path}: HTTP {r.status_code}" + (" (/etc/passwd leaked)" if leaked else ""))

    def lockout(self) -> None:
        """Wrong passwords lock the account (and this address); then even the right one fails."""
        with self.client() as c:
            for _ in range(6):
                self.login(c, password="wrong-" + secrets.token_hex(6))
            r = self.login(c)
            ok = "city_session" not in c.cookies
            self.result("lockout", ok, "high",
                        f"the right password after 6 wrong ones: {'refused' if ok else 'accepted'} "
                        f"(HTTP {r.status_code})")

    def run(self) -> int:
        if not self.login_works():
            return 1
        self.csrf_login()
        self.csrf_forms()
        self.session()
        self.traversal()
        self.lockout()
        return 0


def main(argv: list[str]) -> int:
    url = argv[0] if argv else "http://web:3032/city"
    name = os.environ.get("PROBE_ADMIN", "attacker")
    password = os.environ.get("PROBE_PASSWORD", "")
    if not password:
        print("PROBE_PASSWORD is not set", file=sys.stderr)
        return 2
    probe = Probe(url, name, password)
    if os.environ.get("PROBE_ONLY") == "login":      # the restore test: can a restored admin sign in?
        return 0 if probe.login_works() else 1
    return probe.run()
