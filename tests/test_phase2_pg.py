"""Projects, jobs and the claim against real PostgreSQL; the website's project and job pages."""

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from city.config import Settings
from city.web.app import create_app

from .conftest import SESSION_KEY, MemoryStore, needs_pg, open_records
from .test_web import PW, add_admin, csrf_from, login

pytestmark = needs_pg


async def _setup_claim(records):
    p1 = await records.project_create("one", "/srv/city/projects/one", None)
    p2 = await records.project_create("two", "/srv/city/projects/two", None)
    for p in (p1, p2):
        await records.project_set_repo(p, "ready", "main")
    await records.project_set_status(p1, "active")
    a = await records.job_create(p1, "a", "goal a", capability="code")
    b = await records.job_create(p1, "b", "goal b", capability="code", depends_on=[a])
    c = await records.job_create(p1, "c", "goal c", capability="research")
    d = await records.job_create(p2, "d", "goal d", capability="code")          # paused project
    e = await records.job_create(p1, "e", "goal e", capability="code", priority=5)
    await records.workers_sync([{
        "slug": "w", "name": "W", "adapter": "aider", "image": "x", "config_file": "/x/w.toml", "config": {},
        "capabilities": ["code"], "max_running": 4, "cost_class": "free", "status": "idle", "last_error": None,
        "file_mtime": 1.0}])
    worker = (await records.workers_list())[0]
    return worker, dict(a=a, b=b, c=c, d=d, e=e)


def test_claim_order_dependencies_and_skip_locked(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            worker, j = await _setup_claim(records)
            # Many claims at the same moment: each job is claimed once, never twice.
            results = await asyncio.gather(*[records.job_claim(worker["id"], ["code"]) for _ in range(5)])
            got = sorted(r["id"] for r in results if r)
            assert got == sorted([j["a"], j["e"]])    # b waits for a; c needs research; d's project is paused
            assert all(r["status"] == "claimed" and r["attempts"] == 1 for r in results if r)
            assert await records.job_claim(worker["id"], ["code"]) is None

            await records.job_finish(j["a"], "accepted")
            b = await records.job_claim(worker["id"], ["code"])
            assert b["id"] == j["b"]                   # its dependency is accepted now
            assert b["lease_expires_at"] is not None

            # Expired leases return to ready; a requeued job keeps its attempt count.
            async with pool.connection() as conn:
                await conn.execute("UPDATE jobs SET lease_expires_at = now() - interval '1 min' WHERE id = %s",
                                   (j["b"],))
            assert await records.jobs_requeue_expired() == [j["b"]]
            again = await records.job_claim(worker["id"], ["code"])
            assert again["id"] == j["b"] and again["attempts"] == 1 and again["pause_reason"] is None

            assert await records.job_cancel(j["c"])
            assert not await records.job_retry(j["d"])  # only in review, failed or cancelled
            assert await records.job_retry(j["c"], "try harder")
            assert (await records.job_get(j["c"]))["status"] == "retry"

            # A worker whose file is gone is kept as removed.
            await records.workers_sync([])
            assert (await records.workers_list())[0]["status"] == "removed"
        finally:
            await pool.close()

    asyncio.run(body())


@pytest.fixture
def pg_client(pg_dsn, clock):
    from city.db import make_pool, migrate
    from city.records import Records

    pool = make_pool(pg_dsn, min_size=1, max_size=4)
    records = Records(pool)

    async def startup():
        await pool.open(wait=True)
        async with pool.connection() as conn:
            await migrate(conn)

    store = MemoryStore()
    app = create_app(Settings(projects_dir="/srv/city/projects"), store, SESSION_KEY, records=records, clock=clock,
                     on_startup=startup, on_shutdown=pool.close)
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        c.store = store
        c.records = records
        c.portal_run = lambda coro_fn, *a: c.portal.call(coro_fn, *a)
        yield c


def signed_in(c):
    add_admin(c.store)
    assert login(c).status_code == 303
    page = c.get("/city/projects")
    assert page.status_code == 200
    return csrf_from(page)


def test_pages_need_a_session(pg_client):
    for path in ["/city/projects", "/city/jobs", "/city/projects/1", "/city/jobs/1", "/city/tasks/1"]:
        r = pg_client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/city/"
    r = pg_client.get("/city/projects", headers={"HX-Request": "true"})
    assert r.status_code == 401 and r.headers["hx-redirect"] == "/city/"
    assert pg_client.post("/city/projects", data={"name": "x"}).status_code == 303


def test_project_and_job_flow(pg_client):
    c = pg_client
    csrf = signed_in(c)

    # No CSRF token: refused.
    assert c.post("/city/projects", data={"name": "sandbox"}).status_code == 403

    # A host outside the allowlist is refused with a plain message.
    r = c.post("/city/projects", data={"csrf": csrf, "url": "https://evil.example.com/a/b.git"})
    assert r.status_code == 400 and "host not allowed: evil.example.com" in r.text

    # Check asks the dispatcher for ls-remote; the fragment polls the task.
    r = c.post("/city/projects/check", data={"csrf": csrf, "url": "https://github.com/octocat/Hello-World.git"})
    assert r.status_code == 200 and "Waiting for the dispatcher" in r.text
    task_id = int(re.search(r"/city/tasks/(\d+)", r.text).group(1))
    assert c.get(f"/city/tasks/{task_id}").status_code == 200

    # Clone: the project is created paused, with a clone task.
    r = c.post("/city/projects", data={"csrf": csrf, "url": "https://github.com/octocat/Hello-World.git"})
    assert r.status_code == 303
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    page = c.get(f"/city/projects/{pid}")
    assert "hello-world" in page.text and "Cloning" in page.text and ">paused<" in page.text
    r = c.post("/city/projects", data={"csrf": csrf, "url": "https://github.com/octocat/Hello-World.git"})
    assert r.status_code == 409

    # Empty project, then a job on it.
    r = c.post("/city/projects", data={"csrf": csrf, "name": "sandbox"})
    sid = int(r.headers["location"].rsplit("/", 1)[1])
    r = c.post(f"/city/projects/{sid}/start", data={"csrf": csrf})
    assert "not+ready" in r.headers["location"] or "not%20ready" in r.headers["location"]
    r = c.post(f"/city/projects/{sid}/jobs", data={"csrf": csrf, "title": "Hello", "goal": "Write HELLO.md",
                                                   "capability": "cheap", "priority": "2"})
    assert r.status_code == 303
    job_id = int(r.headers["location"].rsplit("/", 1)[1])
    page = c.get(f"/city/jobs/{job_id}")
    assert page.status_code == 200 and "Write HELLO.md" in page.text and "waiting for a free worker" in page.text
    assert 'hx-get="/city/jobs/%d/live"' % job_id in page.text
    r = c.post(f"/city/projects/{sid}/jobs", data={"csrf": csrf, "title": "", "goal": "x", "depends_on": "999"})
    assert "error=" in r.headers["location"]

    assert f"/city/jobs/{job_id}" in c.get("/city/jobs").text
    assert c.get("/city/jobs?status=ready").status_code == 200

    # Search and project filters: title (case-insensitive), exact id, project, and combined with status.
    other = c.post(f"/city/projects/{sid}/jobs", data={"csrf": csrf, "title": "Draw 100%_map's", "goal": "g"})
    other_id = int(other.headers["location"].rsplit("/", 1)[1])
    link = lambda i: f'href="/city/jobs/{i}"'
    page = c.get("/city/jobs?q=HELLO").text
    assert link(job_id) in page and link(other_id) not in page
    assert link(other_id) in c.get("/city/jobs", params={"q": "100%_map's"}).text
    pct = c.get("/city/jobs", params={"q": "%"}).text                   # a literal %, not a wildcard
    assert link(other_id) in pct and link(job_id) not in pct
    assert "No jobs." in c.get("/city/jobs", params={"q": "zzz-none"}).text
    assert c.get("/city/jobs", params={"q": "'; DROP TABLE jobs; --"}).status_code == 200
    assert link(other_id) in c.get(f"/city/jobs?q={other_id}").text
    assert link(job_id) not in c.get(f"/city/jobs?q={other_id}").text
    assert link(job_id) in c.get(f"/city/jobs?project={sid}&status=ready").text
    assert link(job_id) not in c.get(f"/city/jobs?project={pid}").text
    assert c.get("/city/jobs?project=abc").status_code == 200
    # The tab links keep the search and the project (& is escaped in href).
    assert f"q=HELLO&amp;project={sid}" in c.get(f"/city/jobs?q=HELLO&project={sid}").text

    # Cancel, retry.
    assert c.post(f"/city/jobs/{job_id}/cancel", data={"csrf": csrf}).status_code == 303
    assert "cancelled" in c.get(f"/city/jobs/{job_id}").text
    c.post(f"/city/jobs/{job_id}/retry", data={"csrf": csrf, "feedback": "Please <b>retry</b>"})
    page = c.get(f"/city/jobs/{job_id}")
    assert ">retry<" in page.text and "Please &lt;b&gt;retry&lt;/b&gt;" in page.text

    # Home shows counts; delete needs the typed name.
    assert c.get("/city/").status_code == 200
    r = c.post(f"/city/projects/{sid}/delete", data={"csrf": csrf, "confirm": "nope"})
    assert "error=" in r.headers["location"]
    r = c.post(f"/city/projects/{sid}/delete", data={"csrf": csrf, "confirm": "sandbox"})
    assert r.headers["location"] == "/city/projects"
    assert c.get(f"/city/projects/{sid}").status_code == 404
