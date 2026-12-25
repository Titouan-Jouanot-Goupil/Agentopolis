"""Members: the chat page only, never a change to the city (against PostgreSQL)."""

import importlib
import logging
import pkgutil
import re
from datetime import UTC, datetime

import pytest

from city.auth.passwords import hash_password

from .conftest import needs_pg
from .test_phase4_pg import city  # noqa: F401  (fixture)
from .test_web import PW, csrf_from, login

pytestmark = needs_pg
ALLOWED = {"/chat", "/chat/live", "/chat/workers", "/logout", "/", "/login", "/health", "/health/city"}
READ_ONLY = {"/", "/live", "/workers", "/schedule", "/news"}      # members may look at these, without any form


def all_routes():
    """(method, path with sample values) of every route of every router module."""
    import city.web.routes as package

    out = set()
    for info in pkgutil.iter_modules(package.__path__):
        router = getattr(importlib.import_module(f"{package.__name__}.{info.name}"), "router", None)
        for route in getattr(router, "routes", []):
            path = getattr(route, "path", "")
            if not path or path.startswith(("/language/", "/api/", "/static", "/guest", "/preview/")) or "{sub:path}" in path:
                continue
            path = re.sub(r"\{[^}]+:path\}", "x", re.sub(r"\{[^}:]+\}", "1", path))
            for method in (getattr(route, "methods", None) or set()) - {"HEAD"}:
                out.add((method, path))
    return sorted(out)


def member_session(c, name="bob"):
    c.call(c.store.admin_create, name, hash_password(PW), datetime.now(UTC), "member")
    assert login(c, name).status_code == 303
    return csrf_from(c.get("/city/chat"))


def test_a_member_reaches_nothing_but_the_chat(city):  # noqa: F811
    csrf = member_session(city)
    assert city.get("/city/", follow_redirects=False).status_code == 200       # the live map, read-only
    checked = 0
    for method, path in all_routes():
        if path in ALLOWED or (method == "GET" and path in READ_ONLY):
            continue
        if method == "GET":
            r = city.get("/city" + path, follow_redirects=False)
            assert r.status_code in (303, 403, 404) and r.headers.get("location", "/city/chat").endswith("/chat"), \
                (method, path, r.status_code)
        else:
            r = city.request(method, "/city" + path, data={"csrf": csrf}, follow_redirects=False)
            assert r.status_code in (403, 404, 405), (method, path, r.status_code)
        checked += 1
    assert checked > 40
    page = city.get("/city/chat").text
    assert 'href="/city/projects"' not in page and 'href="/city/security"' not in page and "Chat" in page
    for path in READ_ONLY:                        # read-only: the only form is Sign out
        r = city.get("/city" + path)
        assert r.status_code == 200, path
        forms = re.findall(r'<form[^>]*action="([^"]*)"', r.text)
        assert set(forms) <= {"/city/logout"}, (path, forms)
        assert "hx-post" not in r.text and "/full-stop" not in r.text and "/pause" not in r.text, path


def test_a_member_question_becomes_a_chat_job_and_its_answer_comes_back(city):  # noqa: F811
    from city import chat

    csrf = member_session(city)
    assert city.post("/city/chat", data={"csrf": csrf, "message": "What does the tester do?"},
                     follow_redirects=False).status_code == 303
    project = city.call(city.records.project_by_name, chat.CHAT_PROJECT)
    assert project and project["status"] == "active"
    jobs = city.call(city.records.job_list, project_id=project["id"])
    assert len(jobs) == 1 and jobs[0]["kind"] == "chat" and jobs[0]["capability"] == "research"
    assert "What does the tester do?" in jobs[0]["goal"]
    # Never offered to the planner's reviews, even in review.
    job_id = jobs[0]["id"]

    async def answer():                          # as if a worker had claimed and answered it
        async with city.records.pool.connection() as conn:
            await conn.execute("UPDATE jobs SET status = 'claimed' WHERE id = %s", (job_id,))
        await city.records.job_finish(job_id, "in_review", report={"summary": "It checks the city's health."})
    city.call(answer)
    assert job_id not in {j["id"] for j in city.call(city.records.jobs_awaiting_review)}
    city.call(chat.step, city.records, logging.getLogger("t"), city.tmp)
    page = city.get("/city/chat").text
    assert "It checks the city&#39;s health." in page or "It checks the city's health." in page
    assert city.call(city.records.job_get, job_id)["status"] == "accepted"
    # At most MAX_OPEN questions waiting.
    for i in range(chat.MAX_OPEN):
        city.post("/city/chat", data={"csrf": csrf, "message": f"q{i}"}, follow_redirects=False)
    r = city.post("/city/chat", data={"csrf": csrf, "message": "one too many"}, follow_redirects=False)
    assert "Wait+for+an+answer" in r.headers["location"]


def test_admins_keep_every_page_and_can_chat(city):  # noqa: F811
    from .test_phase4_pg import admin_session

    admin_session(city)
    assert city.get("/city/projects").status_code == 200
    assert city.get("/city/chat").status_code == 200


def test_a_chat_only_claim_never_takes_real_work(city):  # noqa: F811
    """The Claude worker outside its audit days claims with kinds=["chat"] only."""
    from .test_phase4_pg import ready_project

    pid = ready_project(city)
    city.call(city.records.job_create, pid, "Real work", "Do it", done_criteria="done", capability="research")
    workers = city.call(city.records.workers_list)
    assert city.call(city.records.job_claim, workers[0]["id"], ["research"], kinds=["chat"]) is None


def test_admins_see_every_account_and_remove_members_only(city):  # noqa: F811
    from fastapi.testclient import TestClient

    from .test_phase4_pg import admin_session

    city.call(city.store.admin_create, "bob", hash_password(PW), datetime.now(UTC), "member")
    member = TestClient(city.app, base_url="https://testserver", follow_redirects=False)   # bob's own browser
    assert login(member, "bob").status_code == 303
    assert member.get("/city/chat").status_code == 200
    assert member.get("/city/accounts", follow_redirects=False).headers["location"].endswith("/chat")

    csrf = admin_session(city)
    page = city.get("/city/accounts").text
    assert "bob" in page and "member" in page and "CLI only" in page
    admin_name = city.call(city.store.admin_list)[0].name
    # An admin can never be removed from the website, even with the right confirmation.
    r = city.post("/city/accounts/remove-member", data={"csrf": csrf, "name": admin_name, "confirm": admin_name},
                  follow_redirects=False)
    assert "CLI" in r.headers["location"] and city.call(city.store.admin_get, admin_name)
    # A member needs the typed confirmation; then the account and its session are gone at once.
    r = city.post("/city/accounts/remove-member", data={"csrf": csrf, "name": "bob", "confirm": "nope"},
                  follow_redirects=False)
    assert "confirm" in r.headers["location"] and city.call(city.store.admin_get, "bob")
    r = city.post("/city/accounts/remove-member", data={"csrf": csrf, "name": "bob", "confirm": "bob"},
                  follow_redirects=False)
    assert "removed" in r.headers["location"] and city.call(city.store.admin_get, "bob") is None
    assert member.get("/city/chat", follow_redirects=False).status_code == 303      # signed out


def test_the_claude_worker_never_takes_the_chat_drill(city):  # noqa: F811
    """Drill questions (pre_review.drill) are left to the free workers."""
    from city import chat

    pid = city.call(chat.ensure_project, city.records, city.settings)
    job = city.call(city.records.job_create, pid, "Chat drill: x", "q", capability="research", kind="chat")
    city.call(city.records.job_pre_review_set, job, {"canary": "c", "drill": True})

    async def ready_repo():
        async with city.records.pool.connection() as conn:
            await conn.execute("UPDATE projects SET repo_state = 'ready' WHERE id = %s", (pid,))
    city.call(ready_repo)
    worker = city.call(city.records.workers_list)[0]
    assert city.call(city.records.job_claim, worker["id"], ["research"], kinds=["chat"]) is None
    assert city.call(city.records.job_claim, worker["id"], ["research"])["id"] == job      # a free worker may


@pytest.fixture
def two_helpers(city):  # noqa: F811
    """Two workers that can answer, and a chat project ready for claims: (alpha, beta)."""
    from city import chat

    async def prepare():
        pid = await chat.ensure_project(city.records, city.settings)
        async with city.records.pool.connection() as conn:
            await conn.execute("UPDATE projects SET repo_state = 'ready' WHERE id = %s", (pid,))
            await conn.execute("INSERT INTO workers (slug, name, adapter, image, cost_class, capabilities, max_running, status, config_file)"
                               " SELECT s, initcap(s), 'aider', 'x:latest', 'free', '{research}', 1, 'idle', s"
                               " FROM unnest(ARRAY['alpha', 'beta']) s")
        return [next(w for w in await city.records.workers_list() if w["slug"] == s) for s in ("alpha", "beta")]
    return city.call(prepare)


def member(city, name):  # noqa: F811
    """An account in the test's store, and its row in the database, which the claims read."""
    city.call(city.store.admin_create, name, hash_password(PW), datetime.now(UTC), "member")
    account = city.call(city.store.admin_get, name)
    city.call(city.records._exec, "INSERT INTO admins (id, name, password_hash, created_at, updated_at, role)"
              " OVERRIDING SYSTEM VALUE VALUES (%s, %s, 'x', now(), now(), 'member')", (account.id, name))
    return account


def browser(city, name):  # noqa: F811
    from fastapi.testclient import TestClient

    c = TestClient(city.app, base_url="https://testserver", follow_redirects=False)
    assert login(c, name).status_code == 303
    c.csrf = csrf_from(c.get("/city/chat"))
    c.ask = lambda text="Why?": c.post("/city/chat", data={"csrf": c.csrf, "message": text}).headers["location"]
    return c


def claims(city, worker, rivals):  # noqa: F811
    return city.call(city.records.job_claim, worker["id"], ["research"], kinds=["chat"], rivals=rivals)


def test_admins_choose_which_workers_answer_each_member(city, two_helpers):  # noqa: F811
    from .test_phase4_pg import admin_session

    alpha, beta = two_helpers
    records = city.records
    bob, zoe = member(city, "bob"), member(city, "zoe")
    csrf = admin_session(city)
    assert city.get("/city/accounts").text.count('name="workers" value="alpha" checked') == 2     # until an admin says no
    r = city.post("/city/accounts/member-workers", follow_redirects=False,
                  data={"csrf": csrf, "name": "bob", "shown": ["alpha", "beta"], "workers": ["beta"]})
    assert "Saved" in r.headers["location"]
    assert city.call(records.chat_choices, bob.id) == ({"alpha"}, set())
    assert city.get("/city/accounts").text.count('name="workers" value="alpha" checked') == 1
    # Never an admin's list, and never a worker the city does not have.
    me = next(a for a in city.call(city.store.admin_list) if a.role == "admin")
    assert "error" in city.post("/city/accounts/member-workers", follow_redirects=False,
                                data={"csrf": csrf, "name": me.name, "shown": ["alpha"]}).headers["location"]
    city.post("/city/accounts/member-workers", data={"csrf": csrf, "name": "zoe", "shown": ["ghost"]})
    assert city.call(records.chat_choices, zoe.id) == (set(), set())

    assert "error" not in browser(city, "bob").ask()
    assert city.call(records.job_claim, alpha["id"], ["research"]) is None            # refused for bob
    assert claims(city, beta, ["alpha"])["kind"] == "chat"                            # its rival may not answer bob
    assert "error" not in browser(city, "zoe").ask()
    assert claims(city, alpha, ["beta"]) is None                                      # left to beta, which is free
    assert city.call(records.job_claim, alpha["id"], ["research"])["pre_review"]["asker"] == zoe.id
    # Nobody left to answer: the member is told at once instead of waiting for ever.
    city.call(records.chat_refuse, bob.id, {"alpha", "beta"})
    assert "ask+an+admin" in browser(city, "bob").ask()


def test_a_member_chooses_among_the_allowed_workers_only(city, two_helpers):  # noqa: F811
    alpha, beta = two_helpers
    records = city.records
    bob = member(city, "bob")
    c = browser(city, "bob")
    assert c.get("/city/chat").text.count(" checked") == 2

    def choose(*ticked, shown=("alpha", "beta")):
        return c.post("/city/chat/workers", data={"csrf": c.csrf, "shown": list(shown), "workers": list(ticked)}).headers["location"]

    assert "Saved" in choose("beta") and city.call(records.chat_choices, bob.id) == (set(), {"alpha"})
    assert "error" not in c.ask()
    assert city.call(records.job_claim, alpha["id"], ["research"]) is None
    assert city.call(records.job_claim, beta["id"], ["research"])["kind"] == "chat"
    assert "Keep+at+least+one" in choose()
    # The admins refuse beta: it leaves the member's page, and ticking it by hand changes nothing.
    city.call(records.chat_refuse, bob.id, {"beta"})
    assert "Tick+at+least+one" in c.ask()
    assert 'value="beta"' not in c.get("/city/chat").text
    assert "Saved" in choose("alpha", "beta")
    assert city.call(records.chat_choices, bob.id)[0] == {"beta"}
    assert "error" not in c.ask()
    assert city.call(records.job_claim, beta["id"], ["research"]) is None
    assert city.call(records.job_claim, alpha["id"], ["research"])["kind"] == "chat"


def test_the_page_looks_more_often_while_a_question_waits(city, two_helpers):  # noqa: F811
    member(city, "bob")
    c = browser(city, "bob")
    assert "every 10s" in c.get("/city/chat").text
    c.ask()
    page = c.get("/city/chat").text
    assert "every 2s" in page and "waiting for an answer" in page
    assert city.call(city.records.job_claim, two_helpers[0]["id"], ["research"])
    seen = re.search(r'chat/live\?seen=([^"]+)"', page)[1]
    live = c.get(f"/city/chat/live?seen={seen}")
    assert live.status_code == 200 and "a worker is answering" in live.text
