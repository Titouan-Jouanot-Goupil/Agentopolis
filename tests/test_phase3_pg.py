"""Phase 3 against real PostgreSQL: the Workers and Settings pages, the paid
lock, and the dispatcher's test, login and logout containers (fake Docker)."""

import asyncio
import html
import os
import re
from functools import partial

import pytest
from fastapi.testclient import TestClient

from city.config import Settings
from city.dispatcher.service import Dispatcher
from city.web.app import create_app

from .conftest import SESSION_KEY, MemoryStore, needs_pg, open_records
from .test_web import add_admin, csrf_from, login

pytestmark = needs_pg

LOCAL = """name = "Local"
adapter = "aider"
capabilities = ["cheap", "code"]
max_running = 1
enabled = true
[cost]
class = "free"
[model]
name = "ollama_chat/qwen2.5-coder:3b"
endpoint = "http://ollama:11434"
"""
CODEX = """name = "Codex"
adapter = "codex"
capabilities = ["code"]
enabled = false
[cost]
class = "free"
"""
# What Codex 0.172 prints for `codex login --device-auth` (the code is made up).
SIGNIN_SCREEN = ("Starting the ChatGPT device sign-in.\n\nWelcome to Codex [v\x1b[90m0.172.0\x1b[0m]\n"
                 "1. Open this link in your browser and sign in to your account\n"
                 "   \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n\n"
                 "2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m\n   \x1b[94mWXYZ-12345\x1b[0m\n")
PAID = LOCAL.replace('name = "Local"', 'name = "Paid API"').replace(
    'class = "free"', 'class = "paid"\ni_accept_charges = true\nmonthly_cap_eur = 2')

FORM = {"adapter": "aider", "name": "Local two", "slug": "local-2", "cost_class": "free",
        "capabilities": ["cheap", "code"], "rank": "50", "save_for": [],
        "max_running": "1", "job_minutes": "45", "network": "",
        "model_name": "ollama_chat/qwen2.5-coder:3b", "model_endpoint": "http://ollama:11434",
        "model_edit_format": "whole", "codex_sandbox": "container"}


def make_client(pg_dsn, clock, settings):
    from city.db import make_pool, migrate
    from city.records import Records

    pool = make_pool(pg_dsn, min_size=1, max_size=4)
    records = Records(pool)

    async def startup():
        await pool.open(wait=True)
        async with pool.connection() as conn:
            await migrate(conn)

    store = MemoryStore()
    app = create_app(settings, store, SESSION_KEY, records=records, clock=clock, on_startup=startup,
                     on_shutdown=pool.close)
    return TestClient(app, base_url="https://testserver", follow_redirects=False), store, records


@pytest.fixture
def web(pg_dsn, clock, tmp_path):
    workers = tmp_path / "workers"
    workers.mkdir()

    def build(**kw):
        settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(workers), **kw)
        client, store, records = make_client(pg_dsn, clock, settings)
        client.__enter__()
        client.store, client.records, client.settings, client.dir = store, records, settings, workers
        add_admin(store)
        assert login(client).status_code == 303
        client.csrf = csrf_from(client.get("/city/workers"))
        client.sync = lambda: client.portal.call(Dispatcher(settings, records, None).sync_workers, True)
        client.worker = lambda slug: client.portal.call(records.worker_by_slug, slug)
        built.append(client)
        return client

    built: list = []
    yield build
    for c in built:
        c.__exit__(None, None, None)


def test_pages_need_a_session(web):
    c = web()
    c.cookies.clear()
    for path in ["/city/workers", "/city/workers/new", "/city/workers/x", "/city/settings", "/city/workers/cards"]:
        r = c.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/city/", path
    assert c.post("/city/workers", data=FORM).status_code == 303


def test_worker_capabilities_history_save_apply_and_access(web):
    c = web()
    worker_text = LOCAL.replace(
        'capabilities = ["cheap", "code"]',
        'capabilities = ["code"] # keep this comment',
    ).replace("[cost]", "# Keep this file comment.\n[cost]")
    (c.dir / "local.toml").write_text(worker_text)
    drill_text = LOCAL.replace('name = "Local"', 'name = "Drill"').replace(
        'adapter = "aider"', 'adapter = "drill"'
    ).replace('capabilities = ["cheap", "code"]', 'capabilities = ["drill"]')
    (c.dir / "drill-a.toml").write_text(drill_text)
    c.sync()
    worker = c.worker("local")
    drill = c.worker("drill-a")

    project_id = c.portal.call(c.records.project_create, "capability-test",
                               "/srv/city/projects/capability-test", None)
    c.portal.call(c.records.project_set_repo, project_id, "ready", "main")
    c.portal.call(c.records.project_set_status, project_id, "active")

    def finished(title, status, attempts, outcome, *, kind="work", worker_id=worker["id"], capability="code"):
        job_id = c.portal.call(partial(c.records.job_create, project_id, title, title,
                                       capability=capability, kind=kind))
        c.portal.call(c.records._exec,
                      "UPDATE jobs SET status = %s, worker_id = %s, attempts = %s, finished_at = now(),"
                      " report = %s::jsonb WHERE id = %s",
                      (status, worker_id, attempts, '{"outcome":"' + outcome + '"}', job_id))
        return job_id

    finished("accepted once", "accepted", 1, "changes")
    finished("accepted after retry", "accepted", 2, "changes")
    finished("error", "failed", 2, "error")
    finished("error again", "failed", 1, "error")
    finished("error a third time", "failed", 1, "error")      # 2 accepted of 6 (< 40%): remove
    finished("handoff split", "split", 1, "handoff")
    finished("idea", "accepted", 1, "changes", kind="idea")
    finished("drill", "accepted", 1, "changes", worker_id=drill["id"])
    waiting_id = c.portal.call(partial(c.records.job_create, project_id, "needs hard", "needs hard",
                                       capability="hard"))

    page = c.get("/city/workers/capabilities")
    assert page.status_code == 200 and "Worker capabilities" in page.text
    assert "Runs 6" in page.text and "Accepted 2" in page.text and "Came back 2" in page.text
    assert "Failed 3" in page.text and "Avg. attempts 1.33" in page.text
    assert "not enough data" in page.text and f"#{waiting_id}" in page.text
    assert "drill-a" not in page.text and "handoff split" not in page.text
    assert re.search(r'name="capabilities" value="code" form="cap-local" checked', page.text)

    before_apply = (c.dir / "local.toml").read_text()
    applied = c.post("/city/workers/capabilities/local", data={"csrf": c.csrf, "action": "apply"})
    assert applied.status_code == 200 and "Recommendations applied" in applied.text
    assert not re.search(r'name="capabilities" value="code" form="cap-local" checked', applied.text)
    assert (c.dir / "local.toml").read_text() == before_apply

    refused = c.post("/city/workers/capabilities/local",
                     data={"csrf": "bad", "action": "save", "capabilities": "research"})
    assert refused.status_code == 403 and (c.dir / "local.toml").read_text() == before_apply
    saved = c.post("/city/workers/capabilities/local",
                   data={"csrf": c.csrf, "action": "save", "capabilities": "research"})
    assert saved.status_code == 303
    after_save = (c.dir / "local.toml").read_text()
    assert 'capabilities = ["research"] # keep this comment' in after_save
    assert "# Keep this file comment." in after_save
    assert '[model]\nname = "ollama_chat/qwen2.5-coder:3b"' in after_save

    c.cookies.clear()
    unauthenticated = c.get("/city/workers/capabilities")
    assert unauthenticated.status_code == 303 and unauthenticated.headers["location"] == "/city/"


def test_add_test_enable_edit_remove_a_worker(web):
    c = web()
    page = c.get("/city/workers/new")
    assert page.status_code == 200 and "Add a worker" in page.text

    # The preview shows the file and its badge before saving.
    r = c.post("/city/workers/preview", data={**FORM, "csrf": c.csrf})
    assert r.status_code == 200 and ">Free<" in r.text and "Disabled" in r.text
    assert 'name         = "Local two"' in html.unescape(r.text)
    r = c.post("/city/workers/preview", data={**FORM, "csrf": c.csrf, "cost_class": "paid"})
    assert ">Paid<" in r.text and "Locked" in r.text and "allow_paid_workers is false" in r.text
    assert "tick that you accept charges" in r.text and "monthly cap" in r.text
    assert c.post("/city/workers/preview", data=FORM).status_code == 403             # CSRF

    # Save: the file appears, group-writable, and the worker shows after the dispatcher's sync.
    r = c.post("/city/workers", data={**FORM, "csrf": c.csrf})
    assert r.status_code == 303 and r.headers["location"].startswith("/city/workers/local-2?note=")
    path = c.dir / "local-2.toml"
    assert oct(os.stat(path).st_mode & 0o777) == "0o660" and "enabled      = false" in path.read_text()
    assert c.post("/city/workers", data={**FORM, "csrf": c.csrf}).status_code == 409
    bad = c.post("/city/workers", data={**FORM, "csrf": c.csrf, "slug": "Bad Name", "capabilities": []})
    assert bad.status_code == 400 and "File name" in bad.text and "capabilities" in bad.text
    reserved = c.post("/city/workers", data={**FORM, "csrf": c.csrf, "slug": "new"})
    assert reserved.status_code == 400 and "is a page of the website" in reserved.text
    assert "has not read this file yet" in c.get("/city/workers/local-2").text
    c.sync()
    w = c.worker("local-2")
    assert (w["status"], w["cost_class"], w["max_running"]) == ("disabled", "free", 1)
    page = c.get("/city/workers/local-2")
    assert "Disabled" in page.text and "/workers/local-2/enable" in page.text and "Log in" not in page.text
    assert '<section class="panel worker-summary">' in page.text
    cards = c.get("/city/workers/cards").text
    assert 'class="cards worker-cards"' in cards and "local-2.toml" in cards

    # Test files a task for the dispatcher; pressing twice keeps one open task.
    assert c.post("/city/workers/local-2/test", data={"csrf": c.csrf}).status_code == 303
    assert c.post("/city/workers/local-2/test", data={"csrf": c.csrf}).status_code == 303
    task = c.portal.call(c.records.wtask_latest, w["id"], ("test",))
    assert task["status"] == "pending" and task["requested_by"] == "alice"
    assert c.portal.call(c.records.wtask_claim)["id"] == task["id"]
    assert c.portal.call(c.records.wtask_claim) is None
    assert "Test: running" in c.get("/city/workers/local-2/live").text
    assert c.post("/city/workers/local-2/login", data={"csrf": c.csrf}).headers["location"].endswith(
        "needs%20no%20login.")

    # Enable and disable rewrite only the enabled line.
    assert c.post("/city/workers/local-2/enable", data={"csrf": c.csrf}).status_code == 303
    assert "enabled      = true" in path.read_text() and "# Written by the Add worker form" in path.read_text()
    c.sync()
    assert c.worker("local-2")["status"] == "idle"
    c.post("/city/workers/local-2/disable", data={"csrf": c.csrf})
    c.sync()
    assert c.worker("local-2")["status"] == "disabled"

    # Edit: checked before saving, and refused if the file changed meanwhile.
    edit = c.get("/city/workers/local-2/edit")
    sha = re.search(r'name="sha" value="([0-9a-f]+)"', edit.text).group(1)
    text = path.read_text()
    r = c.post("/city/workers/local-2/edit", data={"csrf": c.csrf, "sha": sha, "text": "name = [broken"})
    assert r.status_code == 400 and "Not saved: invalid TOML" in r.text
    r = c.post("/city/workers/local-2/edit", data={"csrf": c.csrf, "sha": sha,
                                                   "text": text.replace('class = "free"', 'class = "cheap"')})
    assert r.status_code == 400 and "unknown cost class" in r.text
    r = c.post("/city/workers/local-2/edit", data={"csrf": c.csrf, "sha": sha, "text": text.replace("45", "30")})
    assert r.status_code == 303 and "job_minutes = 30" in path.read_text()
    r = c.post("/city/workers/local-2/edit", data={"csrf": c.csrf, "sha": sha, "text": text})
    assert r.status_code == 400 and "changed since you opened it" in r.text

    # Remove: the file goes, the history stays.
    assert c.post("/city/workers/local-2/remove", data={"csrf": c.csrf}).status_code == 303
    assert not path.exists()
    c.sync()
    assert c.worker("local-2")["status"] == "removed"
    assert "1 removed worker" in c.get("/city/workers").text
    assert "was removed" in c.get("/city/workers/local-2").text


def test_codex_worker_page_offers_login_and_remove_forgets_it(web):
    c = web()
    (c.dir / "codex.toml").write_text(CODEX)
    c.sync()
    w = c.worker("codex")
    assert w["status"] == "disabled" and w["config"]["login"] is True and w["config"]["network"] == "egress"
    page = c.get("/city/workers/codex")
    assert "Log in" in page.text and "Also delete its saved login" in page.text
    assert "How to log in again" in page.text and "auth.openai.com" in page.text
    assert "Last successful Log in: never recorded" in page.text
    assert c.post("/city/workers/codex/login", data={"csrf": c.csrf}).status_code == 303
    task = c.portal.call(c.records.wtask_latest, w["id"], ("login", "logout"))
    assert task["kind"] == "login"
    # The dispatcher runs it; Codex prints its sign-in screen in color.
    assert c.portal.call(c.records.wtask_claim)["id"] == task["id"]
    c.portal.call(c.records.wtask_output, task["id"], SIGNIN_SCREEN)
    live = c.get("/city/workers/codex/live").text
    assert '<a href="https://auth.openai.com/codex/device" target="_blank" rel="noopener noreferrer">' in live
    assert '<code class="signin-code">WXYZ-12345</code>' in live and "(expires in 15 minutes)" in live
    assert 'class="signin" data-signin-provider="' in live
    assert f'id="signin-{task["id"]}" hx-preserve="true"' in live
    assert "\x1b" not in live and "[90m" not in live and "Open the link shown above" not in live
    r = c.post("/city/workers/codex/cancel", data={"csrf": c.csrf, "task": str(task["id"])})
    assert r.status_code == 303
    assert c.portal.call(c.records.wtask_get, task["id"])["status"] == "cancelled"
    c.post("/city/workers/codex/remove", data={"csrf": c.csrf, "forget_login": "yes"})
    logout = c.portal.call(c.records.wtask_latest, w["id"], ("login", "logout"))
    assert logout["kind"] == "logout" and logout["status"] == "pending"


def test_a_paid_file_is_refused_while_settings_say_no(web):
    c = web()                                                     # allow_paid_workers = false
    (c.dir / "paid.toml").write_text(PAID)
    c.sync()
    w = c.worker("paid")
    assert w["status"] == "locked" and "allow_paid_workers is false" in w["last_error"]
    assert w["max_running"] == 1
    r = c.post("/city/workers/paid/test", data={"csrf": c.csrf})
    assert "locked" in r.headers["location"]
    assert c.portal.call(c.records.wtask_latest, w["id"], ("test",)) is None
    r = c.post("/city/settings/paid-unlock", data={"csrf": c.csrf, "confirm": "PAID"})
    assert "allow_paid_workers%20is%20false" in r.headers["location"]
    assert c.portal.call(c.records.paid_confirmation) is None
    page = c.get("/city/settings")
    assert "Locked." in page.text and "Paid API" in page.text and "0.00 EUR" in page.text


def test_typed_paid_opens_the_first_lock_only(web):
    c = web(allow_paid_workers=True)
    (c.dir / "paid.toml").write_text(PAID)
    (c.dir / "no-cap.toml").write_text(PAID.replace("monthly_cap_eur = 2", ""))
    c.sync()
    assert c.worker("paid")["status"] == "locked" and "PAID not typed" in c.worker("paid")["last_error"]
    assert "Type <strong>PAID</strong>" in c.get("/city/settings").text
    for word in ("paid", "PAID!", "yes", ""):
        c.post("/city/settings/paid-unlock", data={"csrf": c.csrf, "confirm": word})
        assert c.portal.call(c.records.paid_confirmation) is None, word
    assert c.post("/city/settings/paid-unlock", data={"confirm": "PAID"}).status_code == 403    # CSRF
    c.post("/city/settings/paid-unlock", data={"csrf": c.csrf, "confirm": "PAID"})
    assert c.portal.call(c.records.paid_confirmation)["by"] == "alice"
    c.sync()
    assert c.worker("paid")["status"] == "idle"                    # all three locks open
    assert c.worker("no-cap")["status"] == "locked"                # its own file still lacks a cap
    assert "Unlocked" in c.get("/city/settings").text
    c.post("/city/settings/paid-lock", data={"csrf": c.csrf})
    c.sync()
    assert c.worker("paid")["status"] == "locked"


# ---------- the dispatcher's worker containers ----------

class TaskDocker:
    """Records container specs; containers 'print' canned output."""

    def __init__(self, stdout='CITY-RESULT {"ok": true, "answer": "42"}\n'):
        self.stdout = stdout
        self.created: dict[str, dict] = {}
        self.volumes: dict[str, dict] = {}
        self.removed_volumes: list[str] = []
        self.killed: list[str] = []
        self.block = False
        self.released = asyncio.Event()

    async def list(self, label):
        return []

    async def image_exists(self, image):
        return True

    async def image_id(self, image):
        return f"sha256:{image}"

    async def volume_create(self, name, labels):
        self.volumes.setdefault(name, labels)

    async def volume_remove(self, name):
        self.removed_volumes.append(name)
        return self.volumes.pop(name, None) is not None

    async def create(self, name, spec):
        self.created[name] = spec
        return name

    async def start(self, cid):
        pass

    async def wait(self, cid, timeout=None):
        if self.block:
            await self.released.wait()
            return 137
        return 0

    async def logs(self, cid, tail="all"):
        return self.stdout, ""

    async def kill(self, cid):
        self.killed.append(cid)
        self.released.set()

    async def remove(self, cid):
        pass


def dispatcher_test(pg_dsn, tmp_path, files: dict, body, **settings_kw):
    workers = tmp_path / "workers"
    workers.mkdir()
    for name, text in files.items():
        (workers / f"{name}.toml").write_text(text)
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(workers), job_memory_mb=1,
                        memory_reserve_mb=0, **settings_kw)

    async def main():
        records, pool = await open_records(pg_dsn)
        try:
            await body(settings, records)
        finally:
            await pool.close()

    asyncio.run(main())


async def run_task(d, records, slug, kind):
    w = await records.worker_by_slug(slug)
    tid = await records.wtask_create(w["id"], kind, "admin")
    await d.start_worker_tasks()
    await asyncio.gather(*d.worker_tasks.values())
    return await records.wtask_get(tid)


def test_test_login_and_logout_containers(pg_dsn, tmp_path):
    async def body(settings, records):
        docker = TaskDocker()
        d = Dispatcher(settings, records, docker)
        await d.sync_workers(force=True)

        t = await run_task(d, records, "local", "test")
        assert t["status"] == "done" and t["result"]["answer"] == "42", t
        (name, spec), = docker.created.items()
        assert spec["Cmd"] == ["test"] and spec["Labels"]["city.role"] == "test"
        assert spec["HostConfig"]["NetworkMode"] == "city_models" and spec["HostConfig"]["CapDrop"] == ["ALL"]
        assert spec["User"] == "10001:0" and spec["HostConfig"]["ReadonlyRootfs"] is True
        assert "Mounts" not in spec["HostConfig"] and spec["HostConfig"]["Binds"] == []   # no project folder

        t = await run_task(d, records, "local", "login")
        assert t["status"] == "failed" and "needs no login" in t["error"]

        docker.created.clear()
        docker.stdout = ("Open https://auth.example.com/device and enter ABCD-1234\n"
                         "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl\n"
                         'CITY-RESULT {"ok": true, "logged_in": true}\n')
        t = await run_task(d, records, "codex", "login")
        assert t["status"] == "done" and "ABCD-1234" in t["output"]
        assert "eyJ" not in t["output"] and "[hidden]" in t["output"]       # token-shaped text is hidden
        (spec,) = docker.created.values()
        assert spec["Cmd"] == ["login"] and spec["HostConfig"]["NetworkMode"] == "city_egress"
        assert spec["HostConfig"]["Mounts"] == [
            {"Type": "volume", "Source": "city_login-codex", "Target": "/login", "ReadOnly": False}]
        assert docker.volumes["city_login-codex"]["city.worker"] == "codex"
        assert "CITY_LOGIN_DIR=/login" in spec["Env"]

        t = await run_task(d, records, "codex", "logout")
        assert t["status"] == "done" and t["result"] == {"removed": True}
        assert docker.removed_volumes == ["city_login-codex"]

        # A failed check reports the adapter's error.
        docker.stdout = 'CITY-RESULT {"ok": false, "error": "the model answered 41 instead of 42"}\n'
        t = await run_task(d, records, "local", "test")
        assert t["status"] == "failed" and "41 instead of 42" in t["error"]
        docker.stdout = "CITY-ERROR Codex is not signed in with ChatGPT\n"
        t = await run_task(d, records, "codex", "test")
        assert t["status"] == "failed" and "not signed in" in t["error"]

    dispatcher_test(pg_dsn, tmp_path, {"local": LOCAL, "codex": CODEX}, body)


def test_cancel_a_login_and_recover_after_a_restart(pg_dsn, tmp_path):
    async def body(settings, records):
        docker = TaskDocker(stdout="waiting for the code\n")
        docker.block = True
        d = Dispatcher(settings, records, docker)
        await d.sync_workers(force=True)
        w = await records.worker_by_slug("codex")
        tid = await records.wtask_create(w["id"], "login", "admin")
        await d.start_worker_tasks()
        for _ in range(50):
            if (await records.wtask_get(tid))["output"]:
                break
            await asyncio.sleep(0.1)
        assert await records.wtask_cancel(tid)
        await asyncio.wait_for(asyncio.gather(*d.worker_tasks.values()), 10)
        t = await records.wtask_get(tid)
        assert t["status"] == "cancelled" and docker.killed and t["finished_at"] is not None

        # A task left running by a crash fails at the next start.
        tid = await records.wtask_create(w["id"], "test", "admin")
        assert (await records.wtask_claim())["id"] == tid
        await d.recover()
        t = await records.wtask_get(tid)
        assert t["status"] == "failed" and "interrupted" in t["error"]

    dispatcher_test(pg_dsn, tmp_path, {"codex": CODEX}, body)


def test_paid_worker_locks_spend_and_cap(pg_dsn, tmp_path):
    async def body(settings, records):
        docker = TaskDocker()
        d = Dispatcher(settings, records, docker)
        await records.paid_confirm("admin")
        await d.sync_workers(force=True)
        w = await records.worker_by_slug("paid")
        assert w["status"] == "idle" and await d.paid_may_run(w)

        # A run that reports its cost is counted as reported.
        docker.stdout = 'CITY-RESULT {"ok": true, "answer": "42", "cost_eur": 0.25}\n'
        t = await run_task(d, records, "paid", "test")
        assert t["status"] == "done"
        assert (await records.spend_month()) == {"paid": 0.25}
        await d.sync_workers(force=True)
        assert (await records.worker_by_slug("paid"))["status"] == "idle"

        # A run that reports no cost counts as the whole cap: the worker stops.
        docker.stdout = 'CITY-RESULT {"ok": true, "answer": "42"}\n'
        await run_task(d, records, "paid", "test")
        assert (await records.spend_month()) == {"paid": 2.25}
        await d.sync_workers(force=True)
        w = await records.worker_by_slug("paid")
        assert w["status"] == "locked" and "monthly cap reached (2.25 of 2.00 EUR)" in w["last_error"]
        n = len(docker.created)
        t = await run_task(d, records, "paid", "test")
        assert t["status"] == "failed" and len(docker.created) == n                # no container started

        # Without the typed confirmation, nothing paid may run, whatever the files say.
        await records.paid_lock()
        assert not await d.paid_may_run({**w, "status": "idle"})

    dispatcher_test(pg_dsn, tmp_path, {"paid": PAID}, body, allow_paid_workers=True)


def test_restart_with_paid_disallowed_clears_the_confirmation(pg_dsn, tmp_path):
    async def body(settings, records):
        await records.paid_confirm("admin")
        d = Dispatcher(settings, records, TaskDocker())
        await d.recover()
        assert await records.paid_confirmation() is None
        await d.sync_workers(force=True)
        assert (await records.worker_by_slug("paid"))["status"] == "locked"

    dispatcher_test(pg_dsn, tmp_path, {"paid": PAID}, body)


def test_signin_prompt_needs_a_known_site_and_a_code():
    from city.web.routes.workers import signin_prompt

    assert signin_prompt(SIGNIN_SCREEN) == {"url": "https://auth.openai.com/codex/device", "code": "WXYZ-12345",
                                            "expires": "15 minutes"}
    assert signin_prompt(SIGNIN_SCREEN.replace("auth.openai.com", "auth.example.com")) is None
    assert signin_prompt(SIGNIN_SCREEN.replace("WXYZ-12345", "")) is None
    assert signin_prompt(None) is None
