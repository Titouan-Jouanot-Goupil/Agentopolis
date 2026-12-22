"""Members: the chat page only, never a change to the city (against PostgreSQL)."""

import importlib
import logging
import pkgutil
import re
from datetime import UTC, datetime

from city.auth.passwords import hash_password

from .conftest import needs_pg
from .test_phase4_pg import city  # noqa: F401  (fixture)
from .test_web import PW, csrf_from, login

pytestmark = needs_pg
ALLOWED = {"/chat", "/chat/live", "/logout", "/", "/login", "/health", "/health/city"}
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
    city.call(chat.step, city.records, logging.getLogger("t"))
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
