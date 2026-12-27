"""Phase 4 against real PostgreSQL: the planner's API (token, projects, jobs,
accept, retry, split, workers), clone approval, Accept on the Jobs page, and
the Planner page's terminal proxy to a fake ttyd on a unix socket."""

import asyncio
import functools
import json
import threading

import pytest

from city.config import Settings
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg
from .test_phase3_pg import LOCAL, make_client
from .test_web import add_admin, csrf_from, login

pytestmark = needs_pg

TOKEN = "planner-token-for-tests-0123456789abcdef"
# wss: the session cookie is Secure, so the test client sends it only over TLS schemes.
WS = "wss://testserver/city/planner/tty/ws"
JOB = {"title": "Add a README section", "goal": "Explain how to install.", "done_criteria": "README has it."}


@pytest.fixture
def city(pg_dsn, clock, tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "planner_token").write_text(TOKEN + "\n")
    workers = tmp_path / "workers"
    workers.mkdir()
    (workers / "local.toml").write_text(LOCAL)
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(workers),
                        secrets_dir=str(secrets), planner_socket=str(tmp_path / "ttyd.sock"))
    c, store, records = make_client(pg_dsn, clock, settings)
    c.__enter__()
    c.store, c.records, c.settings, c.tmp = store, records, settings, tmp_path
    add_admin(store)
    c.call = lambda fn, *a, **k: c.portal.call(functools.partial(fn, *a, **k))
    c.call(Dispatcher(settings, records, None).sync_workers, True)
    yield c
    c.__exit__(None, None, None)


def api(c, method, path, body=None, token=TOKEN, **params):
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return c.request(method, f"/city/api/planner{path}", headers=headers, params=params or None,
                     content=json.dumps(body) if body is not None else None)


def ready_project(c, name="site"):
    """A project with a ready repository, as if the dispatcher had set it up."""
    pid = c.call(c.records.project_create, name, f"/srv/city/projects/{name}", None)
    c.call(c.records.project_set_repo, pid, "ready", "main")
    return pid


def to_review(c, job_id, report, log_tail=None):
    """As if a worker had run the job and the dispatcher had recorded its report."""
    c.call(c.records._exec, "UPDATE jobs SET status = 'claimed' WHERE id = %s", (job_id,))
    assert c.call(c.records.job_finish, job_id, "in_review", report=report, log_tail=log_tail)


def admin_session(c):
    assert login(c).status_code == 303
    return csrf_from(c.get("/city/projects"))


# ---------- the API ----------

def test_api_needs_the_planner_token(city):
    assert api(city, "GET", "/projects", token=None).status_code == 401
    assert api(city, "GET", "/projects", token="wrong").status_code == 401
    r = api(city, "GET", "/projects")
    assert r.status_code == 200 and r.json() == {"projects": []}
    # An admin's session cookie is not a planner token.
    admin_session(city)
    assert city.get("/city/api/planner/projects").status_code == 401


def test_api_is_closed_without_a_token_file(city):
    (city.tmp / "secrets" / "planner_token").unlink()
    for token in (TOKEN, "", None):
        r = api(city, "GET", "/workers", token=token)
        assert r.status_code == 503 and "make-secrets" in r.json()["error"]


def test_projects_clone_waits_for_approval(city):
    r = api(city, "POST", "/projects", {"url": "https://github.com/octocat/Hello-World.git"})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["name"] == "hello-world" and data["status"] == "awaiting_approval" and "approve" in data["note"]
    project = city.call(city.records.project_by_name, "hello-world")
    assert project["requested_by"] == "planner"
    assert city.call(city.records.task_latest, project["id"]) is None          # nothing cloned yet
    assert api(city, "POST", "/projects", {"url": "https://evil.example.com/x.git"}).status_code == 400
    assert api(city, "POST", "/projects", {"url": "https://github.com/octocat/Hello-World.git"}).status_code == 409
    # It cannot be started before approval.
    assert api(city, "POST", "/projects/hello-world/pause", {"paused": False}).status_code == 409

    csrf = admin_session(city)
    page = city.get(f"/city/projects/{project['id']}").text
    assert "Clone requested by the planner" in page and "Approve and clone" in page
    r = city.post(f"/city/projects/{project['id']}/approve", data={"csrf": csrf})
    assert r.status_code == 303
    assert city.call(city.records.project_by_name, "hello-world")["status"] == "paused"
    assert city.call(city.records.task_latest, project["id"])["kind"] == "clone"
    # A second approval does nothing.
    r = city.post(f"/city/projects/{project['id']}/approve", data={"csrf": csrf})
    assert "no%20clone%20request" in r.headers["location"]


def test_reject_a_clone_request(city):
    api(city, "POST", "/projects", {"url": "https://github.com/octocat/Spoon-Knife", "name": "spoon"})
    pid = city.call(city.records.project_by_name, "spoon")["id"]
    csrf = admin_session(city)
    assert city.post(f"/city/projects/{pid}/reject", data={"csrf": csrf}).status_code == 303
    assert city.call(city.records.project_by_name, "spoon") is None


def test_empty_project_starts_setting_up_and_can_be_started(city):
    r = api(city, "POST", "/projects", {"name": "notes"})
    assert r.status_code == 201 and r.json()["status"] == "paused"
    p = city.call(city.records.project_by_name, "notes")
    assert city.call(city.records.task_latest, p["id"])["kind"] == "init"
    assert api(city, "POST", "/projects/notes/pause", {"paused": False}).status_code == 409   # repo not ready
    city.call(city.records.project_set_repo, p["id"], "ready", "main")
    assert api(city, "POST", "/projects/notes/pause", {"paused": False}).json()["status"] == "active"
    assert api(city, "POST", "/projects/notes/pause", {"paused": True}).json()["status"] == "paused"
    assert api(city, "POST", "/projects/nope/pause", {"paused": True}).status_code == 404


def test_add_jobs_in_a_batch_with_dependencies(city):
    ready_project(city)
    jobs = [JOB, {**JOB, "title": "Second", "depends_on": ["#1"], "capability": "cheap", "priority": 5},
            {**JOB, "title": "Third", "depends_on": ["#1", "#2"], "token_budget": 20000}]
    r = api(city, "POST", "/jobs", {"project": "site", "jobs": jobs})
    assert r.status_code == 201, r.text
    a, b, c3 = r.json()["ids"]
    assert "paused" in r.json()["note"]
    jb = city.call(city.records.job_get, b)
    assert jb["depends_on"] == [a] and jb["capability"] == "cheap" and jb["priority"] == 5
    assert city.call(city.records.job_get, c3)["depends_on"] == [a, b]
    # A later batch can depend on existing jobs of the same project.
    r = api(city, "POST", "/jobs", {"project": "site", "jobs": [{**JOB, "depends_on": [c3]}]})
    assert r.status_code == 201
    listed = api(city, "GET", "/jobs", project="site").json()["jobs"]
    assert [j["id"] for j in listed][:4] == [r.json()["ids"][0], c3, b, a]
    assert listed[1]["depends_on"] == [a, b] and listed[1]["status"] == "ready"


@pytest.mark.parametrize("jobs,needle", [
    ([], "1 to 50"),
    ([{"title": "x", "goal": "y"}], "done_criteria"),
    ([{**JOB, "capability": "magic"}], "capability"),
    ([{**JOB, "depends_on": ["#1"]}], "not a job of this project"),
    ([JOB, {**JOB, "depends_on": ["#2"]}], "earlier job"),
    ([{**JOB, "depends_on": [999999]}], "not a job of this project"),
    ([{**JOB, "priority": 1000}], "priority"),
    ([{**JOB, "token_budget": 5}], "token_budget"),
    ([JOB] * 51, "1 to 50"),
])
def test_add_jobs_refuses_bad_batches(city, jobs, needle):
    ready_project(city)
    r = api(city, "POST", "/jobs", {"project": "site", "jobs": jobs})
    assert r.status_code == 400 and needle in r.json()["error"], r.text
    assert city.call(city.records.job_list) == []                      # nothing half-created


def test_jobs_of_another_project_are_not_dependencies(city):
    ready_project(city, "one")
    ready_project(city, "two")
    other = api(city, "POST", "/jobs", {"project": "one", "jobs": [JOB]}).json()["ids"][0]
    r = api(city, "POST", "/jobs", {"project": "two", "jobs": [{**JOB, "depends_on": [other]}]})
    assert r.status_code == 400


def test_review_accept_retry_split(city):
    ready_project(city)
    a, b, c3 = api(city, "POST", "/jobs", {"project": "site", "jobs": [
        JOB, {**JOB, "title": "B"}, {**JOB, "title": "C", "depends_on": ["#2"]}]}).json()["ids"]
    report = {"summary": "Added the section.", "done": ["README"], "confidence": "high"}
    for j in (a, b):
        to_review(city, j, report, "line 1\nline 2")

    got = api(city, "GET", f"/jobs/{a}").json()
    assert got["report"]["summary"] == "Added the section." and got["done_criteria"] == "README has it."
    assert got["log_tail"] == "line 1\nline 2" and got["project"] == "site"

    assert api(city, "POST", f"/jobs/{a}/accept", {}).json()["status"] == "accepted"
    assert api(city, "POST", f"/jobs/{a}/accept", {}).status_code == 409
    assert api(city, "POST", f"/jobs/{c3}/accept", {}).status_code == 409          # still ready

    assert api(city, "POST", f"/jobs/{b}/retry", {"feedback": ""}).status_code == 400
    assert api(city, "POST", f"/jobs/{b}/retry", {"feedback": "Shorter, please."}).json()["status"] == "retry"
    assert city.call(city.records.job_get, b)["planner_feedback"] == "Shorter, please."

    # Split b: c waited for b, so it now waits for both parts.
    r = api(city, "POST", f"/jobs/{b}/split", {"jobs": [{**JOB, "title": "B1"}, {**JOB, "title": "B2",
                                                                                   "depends_on": ["#1"]}]})
    assert r.status_code == 201, r.text
    b1, b2 = r.json()["into"]
    assert city.call(city.records.job_get, b)["status"] == "split"
    assert city.call(city.records.job_get, b2)["depends_on"] == [b1]
    assert city.call(city.records.job_get, b1)["parent_id"] == b
    assert sorted(city.call(city.records.job_get, c3)["depends_on"]) == [b1, b2]
    assert api(city, "POST", f"/jobs/{b}/split", {"jobs": [JOB]}).status_code == 409   # already split
    assert api(city, "POST", f"/jobs/{a}/split", {"jobs": [JOB]}).status_code == 409   # accepted
    assert api(city, "GET", "/jobs/999999").status_code == 404


def test_list_workers_shows_cost_and_state(city):
    workers = api(city, "GET", "/workers").json()["workers"]
    assert [(w["slug"], w["cost_class"], w["status"]) for w in workers] == [("local", "free", "idle")]
    assert "config" not in workers[0]


def test_accept_on_the_jobs_page(city):
    ready_project(city)
    j = api(city, "POST", "/jobs", {"project": "site", "jobs": [JOB]}).json()["ids"][0]
    csrf = admin_session(city)
    assert "/accept" not in city.get(f"/city/jobs/{j}").text                       # ready: no Accept
    to_review(city, j, {"summary": "ok"})
    assert f"/city/jobs/{j}/accept" in city.get(f"/city/jobs/{j}").text
    assert city.post(f"/city/jobs/{j}/accept", data={"csrf": csrf}).status_code == 303
    assert city.call(city.records.job_get, j)["status"] == "accepted"
    events = [e["kind"] for e in city.call(city.records.events_for_job, j)]
    assert "accepted" in events
    assert f"/city/jobs/{j}/cancel" not in city.get(f"/city/jobs/{j}").text        # accepted: kept
    city.post(f"/city/jobs/{j}/cancel", data={"csrf": csrf})
    assert city.call(city.records.job_get, j)["status"] == "accepted"


def test_cancel_a_job_in_review_or_failed(city):
    """A duplicate in review, or a failed job nobody will retry, can be dropped."""
    ready_project(city)
    a, b = api(city, "POST", "/jobs", {"project": "site", "jobs": [JOB, JOB]}).json()["ids"]
    csrf = admin_session(city)
    to_review(city, a, {"summary": "same as the other one"})
    page = city.get(f"/city/jobs/{a}").text
    assert f"/city/jobs/{a}/cancel" in page and "Retry brings it back" in page
    assert city.post(f"/city/jobs/{a}/cancel", data={"csrf": csrf}).status_code == 303
    assert city.call(city.records.job_get, a)["status"] == "cancelled"
    assert "cancelled" in [e["kind"] for e in city.call(city.records.events_for_job, a)]
    city.call(city.records._exec, "UPDATE jobs SET status = 'failed' WHERE id = %s", (b,))
    assert city.post(f"/city/jobs/{b}/cancel", data={"csrf": csrf}).status_code == 303
    assert city.call(city.records.job_get, b)["status"] == "cancelled"
    assert city.post(f"/city/jobs/{a}/retry", data={"csrf": csrf}).status_code == 303     # and back
    assert city.call(city.records.job_get, a)["status"] in ("ready", "retry")


def test_idea_conversion_and_dismiss_require_admin_and_csrf(city):
    pid = ready_project(city, "ideas")
    split_idea = city.call(city.records.job_create, pid, "Split idea", "Break it down", kind="idea")
    child_ids = city.call(city.records.job_split, split_idea, [{**JOB, "title": "Idea part"}], "planner")
    assert child_ids
    child = city.call(city.records.job_get, child_ids[0])
    assert child["parent_id"] == split_idea and child["kind"] == "idea"
    rerun_id = city.call(city.records.jobs_create, pid, [{**JOB, "title": "Retried idea"}], parent_id=split_idea)[0]
    rerun = city.call(city.records.job_get, rerun_id)
    assert rerun["parent_id"] == split_idea and rerun["kind"] == "idea"
    to_review(city, child["id"], {"summary": "A smaller idea."})

    idea = city.call(city.records.job_create, pid, "Idea title", "Improve the page", "Some context", "It works.",
                     capability="cheap", kind="idea")
    summary = ("Title: Add a useful page\n"
               "Why it helps:\n"
               "It makes the project easier to use.\n"
               "It gives every admin the same context.\n"
               "Files involved: README.md\n"
               "Done criteria:\n"
               "The page explains the feature.\n"
               "The conversion form preserves the section.\n"
               "Size: S")
    to_review(city, idea, {"summary": summary})
    assert city.get(f"/city/jobs/{idea}/turn-into-job").status_code == 303
    csrf = admin_session(city)
    assert "Turn into a job" in city.get(f"/city/jobs/{child['id']}").text
    assert "Dismiss" in city.get(f"/city/jobs/{child['id']}").text
    page = city.get(f"/city/jobs/{idea}").text
    assert "Turn into a job" in page and "Dismiss" in page and "/accept" not in page
    assert "Branch" not in page
    assert city.post(f"/city/jobs/{idea}/dismiss").status_code in (400, 403)
    form = city.get(f"/city/jobs/{idea}/turn-into-job").text
    assert "Add a useful page" in form and 'value="Add a useful page"' in form
    assert "It makes the project easier to use." in form
    assert "README.md" in form and "The page explains the feature." in form
    assert "Run the project&#39;s tests and report the counts." in form
    assert city.post(f"/city/jobs/{idea}/turn-into-job", data={"csrf": "bad", "title": "x", "goal": "y"}).status_code in (400, 403)
    r = city.post(f"/city/jobs/{idea}/turn-into-job", data={"csrf": csrf, "title": "Real task", "goal": "Build it",
                   "done_criteria": "Tests pass", "context": "Edited context"})
    assert r.status_code == 303
    source = city.call(city.records.job_get, idea)
    created = city.call(city.records.job_list, project_id=pid)[0]
    assert source["status"] == "accepted"
    assert r.headers["location"] == f"/city/jobs/{created['id']}"
    before = len(city.call(city.records.job_list, project_id=pid))
    assert city.call(city.records.idea_convert, idea, "alice", pid, "Twice", "g", "", "", "code") is None
    assert len(city.call(city.records.job_list, project_id=pid)) == before     # one job per idea, at most
    assert (created["title"], created["goal"], created["context"], created["done_criteria"], created["kind"],
            created["status"], created["capability"]) == ("Real task", "Build it", "Edited context", "Tests pass",
                                                               "work", "ready", "research")

    dismissed = city.call(city.records.job_create, pid, "Another idea", "Goal", kind="idea", capability="cheap")
    to_review(city, dismissed, {"summary": "Not wanted."})
    assert city.post(f"/city/jobs/{dismissed}/dismiss", data={"csrf": csrf}).status_code == 303
    assert city.call(city.records.job_get, dismissed)["status"] == "cancelled"
    work = city.call(city.records.job_create, pid, "Work", "Goal")
    to_review(city, work, {"summary": "Report"})
    assert city.post(f"/city/jobs/{work}/dismiss", data={"csrf": csrf}).status_code == 400
    assert city.post(f"/city/jobs/{work}/dismiss", data={"csrf": csrf, "next": "/city/jobs?status=ideas"}).status_code == 400

    # one-click Dismiss on the Ideas tab: back to the tab, count drops, `next` must be local
    ids = []
    for n in range(3):
        i = city.call(city.records.job_create, pid, f"Row idea {n}", "Goal", kind="idea", capability="cheap")
        to_review(city, i, {"summary": "x"})
        ids.append(i)
    tab = city.get("/city/jobs?status=ideas").text
    before = city.call(city.records.ideas_to_decide_count)
    assert all(f"/city/jobs/{i}/dismiss" in tab for i in ids)
    assert "/dismiss" not in city.get("/city/jobs").text and "/dismiss" not in city.get("/city/jobs?status=in_review").text
    r = city.post(f"/city/jobs/{ids[0]}/dismiss", data={"csrf": csrf, "next": "/city/jobs?status=ideas"})
    assert (r.status_code, r.headers["location"]) == (303, "/city/jobs?status=ideas")
    assert city.call(city.records.ideas_to_decide_count) == before - 1
    for bad, i in zip(("https://example.com/x", "//example.com", "/other", "/city//example.com", "/city/\\example.com"),
                      ids[1:] + [None] * 3):
        if i is None:
            i = city.call(city.records.job_create, pid, "Bad next idea", "Goal", kind="idea", capability="cheap")
            to_review(city, i, {"summary": "x"})
        r = city.post(f"/city/jobs/{i}/dismiss", data={"csrf": csrf, "next": bad})
        assert r.headers["location"] == f"/city/jobs/{i}", bad
    assert city.get(f"/city/jobs/{work}/turn-into-job").status_code == 400


# ---------- the Planner page and its terminal ----------

class FakeTtyd:
    """ttyd's page, token and WebSocket on a unix socket, like the real one."""

    def __init__(self, path):
        self.path, self.received, self.subprotocols = str(path), [], []
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        from websockets.asyncio.server import unix_serve
        from websockets.datastructures import Headers
        from websockets.http11 import Response

        def http(connection, request):
            if request.path == "/ws":
                return None
            body = b"<html><script>ttyd()</script></html>" if request.path == "/" else b'{"token": ""}'
            ctype = "text/html" if request.path == "/" else "application/json"
            return Response(200, "OK", Headers({"Content-Type": ctype, "Content-Length": str(len(body))}), body)

        async def handler(ws):
            self.subprotocols.append(ws.subprotocol)
            async for msg in ws:
                self.received.append(msg)
                await ws.send(b"0" + (msg if isinstance(msg, bytes) else msg.encode()))

        async def main():
            self.stop = asyncio.Event()
            async with unix_serve(handler, self.path, process_request=http, subprotocols=["tty"]):
                self.ready.set()
                await self.stop.wait()

        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(main())
        self.loop.close()

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(10)
        return self

    def __exit__(self, *exc):
        self.loop.call_soon_threadsafe(self.stop.set)
        self.thread.join(10)


def test_planner_page_without_the_planner(city):
    admin_session(city)
    page = city.get("/city/planner").text
    assert "The planner is not running" in page and "docker compose up -d --build planner" in page
    r = city.get("/city/planner/tty/")
    assert r.status_code == 503 and r.headers["x-frame-options"] == "SAMEORIGIN"


def test_planner_terminal_text_size(city):
    """ttyd reads fontSize from its URL: small on phones by default, ?text= picks."""
    with FakeTtyd(city.settings.planner_socket):
        admin_session(city)
        desktop = city.get("/city/planner", headers={"user-agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"}).text
        assert 'src="/city/planner/tty/?fontSize=14&amp;t=' in desktop
        phone = city.get("/city/planner", headers={"user-agent": "Mozilla/5.0 (Linux; Android 15) Mobile Safari/537.36"}).text
        assert 'src="/city/planner/tty/?fontSize=11&amp;t=' in phone
        assert '?text=small" aria-current="true"' in phone
        large = city.get("/city/planner?text=large").text
        assert 'src="/city/planner/tty/?fontSize=17&amp;t=' in large
        assert "&amp;t=" in large
        odd = city.get("/city/planner?text=%22%3E%3Cscript%3E").text
        assert "fontSize=14" in odd and "<script>" not in odd
        assert city.get("/city/planner/tty/?fontSize=11").status_code == 200   # the page ignores the query
        with city.websocket_connect(WS + "?fontSize=11", subprotocols=["tty"],
                                    headers={"origin": "https://testserver"}) as ws:
            assert ws.accepted_subprotocol == "tty"
            ws.send_bytes(b'{"AuthToken":"","columns":80,"rows":24}')     # settle the relay before closing
            assert ws.receive_bytes().startswith(b"0{")


def test_planner_terminal_logs_why(city, caplog):
    """A refused or closed terminal says why in the web log: the browser only sees 1006."""
    from starlette.websockets import WebSocketDisconnect
    caplog.set_level("INFO", logger="city.web.planner")
    with FakeTtyd(city.settings.planner_socket):
        with pytest.raises(WebSocketDisconnect):
            with city.websocket_connect(WS, headers={"origin": "https://testserver"}):
                pass
        assert "refused: no admin session" in caplog.text
        admin_session(city)
        with pytest.raises(WebSocketDisconnect):
            with city.websocket_connect(WS, headers={"origin": "https://other.example.com"}):
                pass
        assert "refused: origin 'https://other.example.com' is not the page's host 'testserver'" in caplog.text
        with city.websocket_connect(WS, subprotocols=["tty"], headers={"origin": "https://testserver"}) as ws:
            ws.send_bytes(b'{"AuthToken":"","columns":80,"rows":24}')     # settle the relay before closing
            assert ws.receive_bytes().startswith(b"0{")
    assert "planner terminal opened for alice" in caplog.text
    assert "cookie" not in caplog.text.lower()


def test_header_marks_the_current_page(city):
    admin_session(city)
    jobs = city.get("/city/jobs").text
    assert '<a href="/city/jobs" aria-current="page">Jobs</a>' in jobs
    assert '<a href="/city/" aria-current' not in jobs
    home = city.get("/city/").text
    assert '<a href="/city/" class="home" aria-current="page">City</a>' in home
    pid = ready_project(city)
    project = city.get(f"/city/projects/{pid}").text
    assert '<a href="/city/projects" aria-current="page">Projects</a>' in project
    assert '<table class="stack project-table">' in city.get("/city/projects").text  # cards on phones


def test_planner_terminal_needs_a_session_and_the_same_origin(city):
    with FakeTtyd(city.settings.planner_socket):
        assert city.get("/city/planner").status_code == 303                       # signed out
        assert city.get("/city/planner/tty/").status_code == 303
        from starlette.websockets import WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect):
            with city.websocket_connect(WS, headers={"origin": "https://testserver"}):
                pass
        admin_session(city)
        with pytest.raises(WebSocketDisconnect):
            with city.websocket_connect(WS, headers={"origin": "https://evil.example.com"}):
                pass
        with pytest.raises(WebSocketDisconnect):
            with city.websocket_connect(WS):                    # no Origin at all
                pass


def test_planner_terminal_relays_through_the_socket(city):
    with FakeTtyd(city.settings.planner_socket) as ttyd:
        admin_session(city)
        page = city.get("/city/planner")
        assert '<iframe class="terminal"' in page.text and "extra usage" in page.text
        r = city.get("/city/planner/tty/")
        assert r.status_code == 200 and "ttyd()" in r.text
        assert r.text.endswith('<script src="/city/static/terminal-scroll.js" defer></script>')      # finger scrolling
        assert city.get("/city/static/terminal-scroll.js").status_code == 200
        assert r.headers["cache-control"] == "no-store"
        csp = r.headers["content-security-policy"]
        assert "'unsafe-inline'" in csp and "frame-ancestors 'self'" in csp and r.headers["x-frame-options"] == "SAMEORIGIN"
        assert "connect-src 'self' wss://testserver;" in csp           # named: 'self' does not cover wss everywhere
        behind_nginx = city.get("/city/planner/tty/", headers={"host": "example.com", "x-forwarded-proto": "https"})
        assert "connect-src 'self' wss://example.com;" in behind_nginx.headers["content-security-policy"]
        odd = city.get("/city/planner/tty/", headers={"host": "x;script-src *"})
        assert "script-src *" not in odd.headers.get("content-security-policy", "")
        assert "'unsafe-inline'" not in page.headers["content-security-policy"]          # only the terminal
        token = city.get("/city/planner/tty/token")
        assert token.json() == {"token": ""} and token.headers["cache-control"] == "no-store"
        assert city.get("/city/planner/tty/other").status_code == 404
        with city.websocket_connect(WS, subprotocols=["tty"],
                                    headers={"origin": "https://testserver"}) as ws:
            assert ws.accepted_subprotocol == "tty"
            ws.send_bytes(b'{"AuthToken":"","columns":80,"rows":24}')
            assert ws.receive_bytes() == b'0{"AuthToken":"","columns":80,"rows":24}'
            ws.send_bytes(b"0ls\r")
            assert ws.receive_bytes() == b"00ls\r"
        assert ttyd.subprotocols == ["tty"] and ttyd.received[1] == b"0ls\r"
