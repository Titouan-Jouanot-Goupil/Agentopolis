import asyncio
import re
from datetime import UTC, datetime

import pytest

from city.auth.passwords import hash_password

PW = "correct-horse-battery-9"


def add_admin(store, name="alice", pw=PW):
    asyncio.run(store.admin_create(name, hash_password(pw), datetime.now(UTC)))


def csrf_from(resp):
    return re.search(r'name="csrf" value="([^"]+)"', resp.text).group(1)


def login(client, name="alice", pw=PW, headers=None):
    page = client.get("/city/")
    return client.post("/city/login", data={"name": name, "password": pw, "csrf": csrf_from(page)}, headers=headers)


# ---- base path ----

def test_city_redirects_to_city_slash(client):
    r = client.get("/city")
    assert r.status_code == 308
    assert r.headers["location"] == "/city/"


def test_city_slash_shows_login_page(client):
    r = client.get("/city/")
    assert r.status_code == 200
    assert '<form method="post" action="/city/login"' in r.text
    assert 'href="/city/static/city.css"' in r.text
    assert '<section class="card login-card">' in r.text
    assert 'data-install-app aria-haspopup="dialog">Install app</button>' in r.text


def test_signed_in_base_links_stylesheet_and_renders_phone_menu(client, store):
    add_admin(store)
    assert login(client).status_code == 303
    page = client.get("/city/")
    assert page.status_code == 200
    assert 'href="/city/static/city.css"' in page.text
    assert 'id="main-nav-toggle" aria-label="Show navigation" aria-controls="main-nav"' in page.text
    assert 'for="main-nav-toggle" aria-hidden="true"' in page.text
    assert '<div class="nav-container" id="main-nav">' in page.text
    assert '<nav aria-label="Main">' in page.text
    assert 'href="/city/" class="home" aria-current="page"' in page.text


@pytest.mark.parametrize("path", ["/", "/login", "/health", "/static/city.css", "/cityx", "/docs", "/city/docs",
                                  "/city/openapi.json"])
def test_nothing_outside_base_path(client, path):
    assert client.get(path).status_code == 404


def test_static_assets_under_base_path(client):
    assert client.get("/city/static/city.css").status_code == 200
    r = client.get("/city/static/htmx.min.js")
    assert r.status_code == 200 and "htmx" in r.text


def test_no_signup_route(client):
    for path in ["/city/signup", "/city/register", "/city/admin", "/city/admins"]:
        assert client.post(path).status_code in (404, 405)


def test_custom_base_path(store, clock):
    from fastapi.testclient import TestClient

    from city.config import Settings
    from city.web.app import create_app

    from .conftest import SESSION_KEY

    app = create_app(Settings(base_path="/town"), store, SESSION_KEY, clock=clock)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        assert c.get("/town").headers["location"] == "/town/"
        assert "/town/login" in c.get("/town/").text
        assert c.get("/city/").status_code == 404


# ---- health and headers ----

def test_health(client, store):
    r = client.get("/city/health")
    assert r.status_code == 200 and r.json() == {"status": "ok", "db": "ok"}
    store.down = True
    assert client.get("/city/health").status_code == 503


def _city_health_client(store, snapshot):
    from fastapi.testclient import TestClient

    from city.config import Settings
    from city.web.app import create_app

    class FakeRecords:
        async def live_get(self):
            return snapshot

        async def job_counts(self):
            return {"ready": 2}

    from .conftest import SESSION_KEY

    app = create_app(Settings(), store, SESSION_KEY, records=FakeRecords())
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def test_city_health_all_ok(store):
    snapshot = {"age_s": 2.0, "services": {"web": {"state": "running", "health": "healthy"}},
                "errors": ["sensitive detail"], "jobs": {"private": "title"}}
    with _city_health_client(store, snapshot) as c:
        r = c.get("/city/health/city")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.json() == {"status": "ok", "db": "ok", "dispatcher": {"status": "ok", "age_s": 2.0},
                        "services": [{"name": "web", "state": "running", "health": "healthy"}],
                        "jobs": {"ready": 2}}


def test_city_health_stale_dispatcher(store):
    snapshot = {"age_s": 31, "services": {"web": {"state": "running", "health": "healthy"}}}
    with _city_health_client(store, snapshot) as c:
        r = c.get("/city/health/city")
    assert r.status_code == 503
    assert r.json()["dispatcher"]["status"] == "stale"


def test_city_health_db_down(store):
    store.down = True
    snapshot = {"age_s": 1, "services": {"web": {"state": "running", "health": "healthy"}}}
    with _city_health_client(store, snapshot) as c:
        r = c.get("/city/health/city")
    assert r.status_code == 503
    assert r.json()["db"] == "down"


def test_city_health_records_down_is_503_not_500(store):
    from fastapi.testclient import TestClient

    from city.config import Settings
    from city.web.app import create_app

    from .conftest import SESSION_KEY

    class DownRecords:
        async def live_get(self):
            raise ConnectionError("db down")

        async def job_counts(self):
            raise ConnectionError("db down")

    app = create_app(Settings(), store, SESSION_KEY, records=DownRecords())
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        r = c.get("/city/health/city")
    assert r.status_code == 503
    assert r.json()["db"] == "down" and r.json()["dispatcher"]["status"] == "missing"


def test_security_headers_everywhere(client):
    for path in ["/city/", "/city/health", "/nope"]:
        h = client.get(path).headers
        assert "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff"
        assert h["x-frame-options"] == "DENY"
        assert "max-age=" in h["strict-transport-security"]
        assert h["permissions-policy"] == "camera=(), microphone=(self), geolocation=()"
        assert "server" not in h or "uvicorn" not in h["server"].lower()


# ---- login ----

def test_login_success_sets_hardened_cookie(client, store):
    add_admin(store)
    r = login(client)
    assert r.status_code == 303 and r.headers["location"] == "/city/"
    cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("city_session="))
    low = cookie.lower()
    assert "httponly" in low and "secure" in low and "samesite=strict" in low and "path=/city" in low
    home = client.get("/city/")
    assert "Signed in as <strong>alice</strong>" in home.text
    assert home.headers["cache-control"] == "no-store"


def test_job_preview_view_requires_admin_and_ready_preview(store, clock, tmp_path):
    from fastapi.testclient import TestClient

    from city.config import Settings
    from city.web.app import create_app
    from .conftest import SESSION_KEY

    class PreviewRecords:
        async def job_get(self, job_id):
            return {"id": job_id} if job_id in (5, 6) else None

        async def preview_get(self, job_id):
            return {"status": "ready"} if job_id == 5 else None

    site = tmp_path / "5"
    site.mkdir()
    (site / "index.html").write_text("<h1>preview</h1>")
    app = create_app(Settings(previews_dir=str(tmp_path)), store, SESSION_KEY,
                     records=PreviewRecords(), clock=clock)
    add_admin(store)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        page = f"/city/jobs/5/preview/view"
        r = c.get(page)
        assert r.status_code == 303 and r.headers["location"] == "/city/"
        assert login(c).status_code == 303
        r = c.get(page)
        assert r.status_code == 200
        assert "&larr; Back to job 5" in r.text
        assert 'href="/city/preview/5/' in r.text and ">Open in browser</a>" in r.text
        frame = re.search(r"<iframe\b[^>]*>", r.text).group(0)
        assert 'src="/city/preview/5/"' in frame
        assert 'sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads"' in frame
        assert "allow-same-origin" not in frame
        assert c.get("/city/jobs/6/preview/view").status_code == 404
        assert c.get("/city/jobs/99/preview/view").status_code == 404

        r = c.get("/city/preview/5/")
        assert r.status_code == 303
        preview = c.get(r.headers["location"])
        assert preview.status_code == 200 and preview.text == "<h1>preview</h1>"
        assert "frame-ancestors 'self';" in preview.headers["content-security-policy"]
        assert preview.headers["x-frame-options"] == "SAMEORIGIN"


def test_session_token_not_stored_in_clear(client, store):
    add_admin(store)
    r = login(client)
    token = r.cookies["city_session"]
    assert all(token.encode() != k for k in store.sessions)


def test_wrong_password(client, store):
    add_admin(store)
    r = login(client, pw=PW + "x")
    assert r.status_code == 401 and "Wrong name or password" in r.text
    assert "city_session" not in r.cookies


def test_unknown_admin_same_message(client):
    r = login(client, name="nobody")
    assert r.status_code == 401 and "Wrong name or password" in r.text


def test_login_requires_csrf(client, store):
    add_admin(store)
    client.get("/city/")
    r = client.post("/city/login", data={"name": "alice", "password": PW, "csrf": "forged.token"})
    assert r.status_code == 403
    client.cookies.clear()
    r = client.post("/city/login", data={"name": "alice", "password": PW, "csrf": ""})
    assert r.status_code == 403
    assert not store.sessions


def test_five_failures_lock_account_for_15_minutes(client, store, clock):
    add_admin(store)
    for _ in range(5):
        assert login(client, pw="wrong-password-123!!!!").status_code == 401
    # Even the right password is refused while locked.
    r = login(client)
    assert r.status_code == 429 and "15 minutes" in r.text
    clock.advance(minutes=14)
    assert login(client).status_code == 429
    clock.advance(minutes=1, seconds=1)
    assert login(client).status_code == 303


def test_lock_applies_to_ip_across_accounts(client, store):
    add_admin(store, "alice")
    add_admin(store, "bob")
    ip = {"x-real-ip": "203.0.113.7"}
    for name in ["n1", "n2", "n3", "n4", "n5"]:
        login(client, name=name, pw="x", headers=ip)
    assert login(client, name="bob", headers=ip).status_code == 429
    # Another IP can still log in as bob.
    assert login(client, name="bob", headers={"x-real-ip": "198.51.100.1"}).status_code == 303


def test_lock_applies_to_account_across_ips(client, store):
    add_admin(store)
    for i in range(5):
        login(client, pw="x", headers={"x-real-ip": f"198.51.100.{i}"})
    assert login(client, headers={"x-real-ip": "198.51.100.99"}).status_code == 429


def test_every_attempt_logged(client, store):
    add_admin(store)
    login(client, pw="bad")
    login(client)
    assert [a[3] for a in store.attempts] == ["bad", "ok"]


def test_session_expires_after_12_idle_hours(client, store, clock):
    add_admin(store)
    login(client)
    clock.advance(hours=11, minutes=59)
    assert "Signed in" in client.get("/city/").text      # activity refreshes the session
    clock.advance(hours=11, minutes=59)
    assert "Signed in" in client.get("/city/").text
    clock.advance(hours=12, seconds=1)
    assert "Sign in" in client.get("/city/").text and "Signed in" not in client.get("/city/").text
    assert not store.sessions


def test_logout_needs_csrf(client, store):
    add_admin(store)
    login(client)
    assert client.post("/city/logout", data={"csrf": "nope"}).status_code == 403
    assert "Signed in" in client.get("/city/").text
    token = csrf_from(client.get("/city/"))
    r = client.post("/city/logout", data={"csrf": token})
    assert r.status_code == 303
    assert "Signed in" not in client.get("/city/").text
    assert not store.sessions


def test_password_reset_closes_sessions(client, store):
    add_admin(store)
    login(client)
    asyncio.run(store.admin_set_password("alice", hash_password(PW + "2"), datetime.now(UTC)))
    assert "Signed in" not in client.get("/city/").text


def test_cli_creates_a_member():
    from city import cli
    from .conftest import MemoryStore

    store = MemoryStore()
    args = type("A", (), {"name": "bob", "generate": True, "member": True})()
    assert asyncio.run(cli.admin_create(store, args)) == 0
    assert asyncio.run(store.admin_get("bob")).role == "member"
