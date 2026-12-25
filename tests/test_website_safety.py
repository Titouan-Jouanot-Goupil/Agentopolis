"""What the 0.9.91 audit found in the website: what a member may see, sign-ins under load,
sessions that end, and pages that refresh themselves for nothing."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from city.auth.passwords import hash_password
from city.auth.sessions import MAX_AGE, SessionManager
from city.web.pagecheck import an_admin

from .conftest import SESSION_KEY, MemoryStore, needs_pg
from .test_members_pg import member_session
from .test_phase4_pg import city, ready_project  # noqa: F401  (fixture)
from .test_web import PW, csrf_from, login

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
TEMPLATES = Path(__file__).resolve().parents[1] / "city/web/templates"


@needs_pg
def test_a_member_sees_that_the_city_lives_not_what_it_works_on(city):  # noqa: F811
    records = city.records
    pid = city.call(records.project_create, "secret-client-site", "/x", None)
    city.call(records.project_set_repo, pid, "ready", "main")
    city.call(records.project_set_status, pid, "active")
    running = city.call(records.job_create, pid, "Fix the payroll page", "g")
    asked = city.call(records.job_create, pid, "Ask for the bank name", "g")
    city.call(records._exec, "UPDATE jobs SET status = 'claimed', log_tail = 'reading payroll.csv',"
              " worker_id = (SELECT id FROM workers ORDER BY id LIMIT 1) WHERE id = %s", (running,))
    city.call(records._exec, "UPDATE jobs SET status = 'waiting_input', questions = '[\"Which bank?\"]' WHERE id = %s", (asked,))
    private = ("secret-client-site", "payroll", "bank name", "/services/")
    member_session(city)
    for path in ("/city/", "/city/live", "/city/live?design=isometric", "/city/live?design=metro"):
        text = city.get(path).text
        assert not [p for p in private if p in text], path
        assert "Project A" in text



@needs_pg
def test_a_refresh_draws_only_the_design_on_the_screen(city):  # noqa: F811
    member_session(city)
    page, one = city.get("/city/").text, city.get("/city/live?design=classic").text
    assert "map-layout-isometric" in page and "map-layout-" not in one and len(one) < len(page)
    assert "map-layout-orbit" in city.get("/city/live?design=orbit").text


@needs_pg
def test_the_chat_refreshes_only_when_something_is_new(city):  # noqa: F811
    csrf = member_session(city)
    url = re.search(r'hx-get="([^"]*chat/live[^"]*)"', city.get("/city/chat").text)[1]
    assert city.get(url).status_code == 204
    city.post("/city/chat", data={"csrf": csrf, "message": "hello"}, follow_redirects=False)
    fresh = city.get(url)
    assert fresh.status_code == 200 and "hello" in fresh.text and url not in fresh.text


def manager():
    store = MemoryStore()
    asyncio.run(store.admin_create("alice", "x", NOW))
    return store, SessionManager(store, SESSION_KEY, timedelta(hours=12))


def test_a_page_left_open_does_not_keep_its_session_alive():
    store, sessions = manager()
    token = asyncio.run(sessions.create(1, NOW))
    for hour in range(1, 12):
        assert asyncio.run(sessions.load(token, NOW + timedelta(hours=hour), active=False))
    assert asyncio.run(sessions.load(token, NOW + timedelta(hours=13), active=False)) is None


def test_a_session_ends_in_any_case():
    store, sessions = manager()
    token = asyncio.run(sessions.create(1, NOW))
    at = NOW
    while at < NOW + MAX_AGE - timedelta(hours=10):
        at += timedelta(hours=10)
        assert asyncio.run(sessions.load(token, at)) is not None
    assert asyncio.run(sessions.load(token, NOW + MAX_AGE + timedelta(minutes=1))) is None


def test_only_a_person_keeps_a_session_alive():
    """htmx's GETs are refreshes; a page opened or a form sent is a person."""
    from types import SimpleNamespace

    from city.web.routes.login import current_session
    seen = []

    class Sessions:
        async def load(self, token, now, active):
            seen.append(active)
    state = SimpleNamespace(sessions=Sessions(), clock=lambda: NOW)
    for method, headers in (("GET", {}), ("GET", {"hx-request": "true"}), ("POST", {"hx-request": "true"})):
        asyncio.run(current_session(SimpleNamespace(app=SimpleNamespace(state=state), cookies={}, method=method,
                                                    headers=headers)))
    assert seen == [True, False, True]


def test_password_checks_run_two_at_a_time(client, monkeypatch):
    import threading
    import time

    from city.auth import passwords
    now, most = 0, 0
    lock = threading.Lock()

    def slow(*_):
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.05)
        with lock:
            now -= 1
        return False
    monkeypatch.setattr(passwords, "verify_dummy", slow)
    csrf = csrf_from(client.get("/city/"))
    with client:
        threads = [threading.Thread(target=client.post, args=("/city/login",), kwargs={
            "data": {"csrf": csrf, "name": f"n{i}", "password": "x"}, "headers": {"x-real-ip": f"10.0.0.{i}"}})
            for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
    assert 1 <= most <= 2


def test_the_page_check_signs_in_as_an_admin():
    store = MemoryStore()
    asyncio.run(store.admin_create("bob", hash_password(PW), NOW, "member"))
    assert asyncio.run(an_admin(store)) is None
    asyncio.run(store.admin_create("alice", hash_password(PW), NOW))
    assert asyncio.run(an_admin(store)).name == "alice"


@pytest.mark.parametrize("path", sorted(p.name for p in TEMPLATES.rglob("*.html")))
def test_a_refresh_goes_on_after_one_failed_answer(path):
    """`load delay` asks once per copy of the element: one failed answer and the page stands still."""
    text = next(TEMPLATES.rglob(path)).read_text()
    assert "load delay" not in text
    ids = re.findall(r'<\w+[^>]* id="([\w-]+)"[^>]*hx-get=', text)
    assert len(ids) == len(set(ids))
