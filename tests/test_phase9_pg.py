"""Phase 9 against PostgreSQL: the new tables (an unlogged live state, minute
averages, diffs, previews, questions, workers' status_since), the dispatcher's
pause, diffs, answers, restarts and preview builds, and the website's City
page, banner, service pages, answers, previews and task graph."""

import asyncio
import functools
import json
import re
import subprocess
import time
from datetime import UTC, datetime, timedelta

import pytest

from city.config import Settings
from city.dispatcher.service import Dispatcher
from city.tester.incidents import IncidentWatch

from .conftest import needs_pg, open_records
from .test_adapter import FAKE_AIDER
from .test_dispatcher import WORKER, FakeDocker
from .test_phase3_pg import LOCAL, make_client
from .test_phase4_pg import TOKEN, api
from .test_web import add_admin, csrf_from, login

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = needs_pg


@pytest.fixture
def city9(pg_dsn, clock, tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "planner_token").write_text(TOKEN + "\n")
    workers = tmp_path / "workers"
    workers.mkdir()
    (workers / "local.toml").write_text(LOCAL)
    (tmp_path / "previews").mkdir()
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(workers),
                        secrets_dir=str(secrets), planner_socket=str(tmp_path / "ttyd.sock"),
                        previews_dir=str(tmp_path / "previews"))
    c, store, records = make_client(pg_dsn, clock, settings)
    c.__enter__()
    c.store, c.records, c.settings, c.tmp = store, records, settings, tmp_path
    add_admin(store)
    c.call = lambda fn, *a, **k: c.portal.call(functools.partial(fn, *a, **k))
    c.call(Dispatcher(settings, records, None).sync_workers, True)
    assert login(c).status_code == 303
    c.csrf = csrf_from(c.get("/city/projects"))
    yield c
    c.__exit__(None, None, None)


def live_snapshot(**services):
    return {"sampled_at": datetime.now(UTC).isoformat(), "known": sorted(services), "services": services,
            "jobs": {}, "dispatcher": {"running": 0, "previews": [], "max_running": 4, "waiting_memory": False}}


# ---------- records ----------

def test_phase9_records(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            row = await records._one("SELECT relpersistence FROM pg_class WHERE relname = 'live_state'"
                                     " AND relnamespace = current_schema()::regnamespace")
            assert row["relpersistence"] == "u"                     # unlogged: no WAL every 2 s
            await records.live_save("live", {"services": {"db": {"state": "running"}}})
            got = await records.live_get()
            assert got["services"]["db"]["state"] == "running" and 0 <= got["age_s"] < 5
            assert await records.live_get("live_logs") is None

            now = datetime.now(UTC).replace(second=0, microsecond=0)
            rows = [(now - timedelta(days=8), "service", "db", "green", 1.0, 2.0, 0.5, 100),
                    (now - timedelta(minutes=5), "service", "db", "red", 0.0, 0.0, None, None),
                    (now, "service", "db", "green", 3.0, 4.0, 1.5, 200)]
            await records.live_minutes_add(rows)
            await records.live_minutes_add(rows[2:])               # the same minute again: kept once
            assert [r["state"] for r in await records.live_minutes_for("service", "db")] == ["red", "green"]
            assert await records.live_minutes_prune() == 1

            await records.city_pause("alice")
            assert (await records.city_paused())["by"] == "alice"
            assert await records.city_resume() and await records.city_paused() is None

            # workers: status_since moves only when the status changes
            await records.workers_sync([{"slug": "w", "name": "W", "adapter": "aider", "image": "i", "config_file": "f",
                                         "config": {}, "capabilities": ["cheap"], "max_running": 1,
                                         "cost_class": "free", "status": "idle", "last_error": None,
                                         "file_mtime": 1.0}])
            w = (await records.workers_list())[0]
            await records._exec("UPDATE workers SET status_since = now() - interval '1 hour' WHERE id = %s",
                                (w["id"],))
            await records.worker_set_status(w["id"], "idle")
            assert (await records.worker_get(w["id"]))["status_since"] < datetime.now(UTC) - timedelta(minutes=50)
            await records.worker_set_status(w["id"], "error", "crashed")
            assert (await records.worker_get(w["id"]))["status_since"] > datetime.now(UTC) - timedelta(minutes=1)

            # questions: a job that waits for the admin's answers
            pid = await records.project_create("site", "/srv/city/projects/site", None)
            ids = await records.jobs_create(pid, [
                {"title": "Ask", "goal": "Ask the owner", "done_criteria": "answered",
                 "questions": ["Which laptop?", "Price?"]},
                {"title": "Write", "goal": "Write the section", "done_criteria": "written", "depends_on": ["#1"]}])
            ask, write = [await records.job_get(i) for i in ids]
            assert ask["status"] == "waiting_input" and ask["questions"] == ["Which laptop?", "Price?"]
            assert write["status"] == "ready" and write["questions"] is None
            assert not await records.job_answer(write["id"], ["x"], "alice")      # no questions
            assert await records.job_answer(ask["id"], ["A ThinkPad", "220 euros"], "alice")
            ask = await records.job_get(ask["id"])
            assert ask["status"] == "in_review" and ask["report"]["outcome"] == "answered"
            assert ask["report"]["answers"][1] == {"question": "Price?", "answer": "220 euros"}
            assert not await records.job_answer(ask["id"], ["again", "again"], "alice")   # answered once
            assert await records.job_answers_for([ask["id"], write["id"]]) == [
                {"job": ask["id"], "title": "Ask", "answers": ask["report"]["answers"]}]
            assert [e["kind"] for e in await records.events_for_job(ask["id"])][0] == "answered"
            graph = await records.job_graph(pid)
            assert {g["id"]: g["has_questions"] for g in graph} == {ask["id"]: True, write["id"]: False}

            # diffs and previews
            await records.job_diff_save(write["id"], "diff --git a/x b/x", False, "abc")
            await records.job_diff_save(write["id"], "+new", True, "def")
            d = await records.job_diff_get(write["id"])
            assert (d["diff"], d["truncated"], d["head"]) == ("+new", True, "def")
            assert await records.preview_request(write["id"], "alice")
            assert not await records.preview_request(write["id"], "bob")        # one is waiting already
            p = await records.preview_claim()
            assert p["job_id"] == write["id"] and p["status"] == "building" and await records.preview_claim() is None
            await records.preview_output(write["id"], "building...")
            await records.preview_finish(write["id"], True, "done", head="def")
            p = await records.preview_get(write["id"])
            assert (p["status"], p["log"], p["head"]) == ("ready", "done", "def")
            assert await records.preview_request(write["id"], "bob")            # build it again
            await records.preview_claim()
            assert await records.previews_interrupted() == 1
            assert (await records.preview_get(write["id"]))["status"] == "failed"
            assert await records.preview_job_ids() == {write["id"]}
            await records.project_preview_set(pid, "npm ci", "npm run build", "dist")
            assert (await records.project_get(pid))["output_dir"] == "dist"
            assert await records.stask_create("restart", "alice", {"service": "ollama"})
        finally:
            await pool.close()

    asyncio.run(body())


# ---------- the dispatcher ----------

class Phase9Docker(FakeDocker):
    def __init__(self, fake_aider):
        super().__init__(fake_aider)
        self.restarted = []
        self.services = []

    async def list(self, label, all_=True):
        return self.services if label.startswith("com.docker.compose.project=") else []

    async def restart(self, cid, stop_timeout=10):
        self.restarted.append(cid)


async def setup_city(records, d, tmp_path):
    pid = await records.project_create("demo", str(tmp_path / "projects" / "demo"), None)
    await records.task_create("init", {"branch": "main"}, pid)
    d.projects_root.mkdir()
    await d.tick()
    await asyncio.gather(*d.git_tasks.values())
    await records.project_set_status(pid, "active")
    return pid


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_a_run_saves_its_diff_gets_the_answers_and_waits_while_the_city_is_paused(pg_dsn, tmp_path):
    (tmp_path / "workers").mkdir()
    (tmp_path / "workers" / "fake.toml").write_text(WORKER)
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER)
    fake.chmod(0o755)
    (tmp_path / "previews").mkdir()
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"),
                        job_memory_mb=1, memory_reserve_mb=0, preview_memory_mb=512,
                        previews_dir=str(tmp_path / "previews"))

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase9Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await setup_city(records, d, tmp_path)
            ask, job_id = await records.jobs_create(pid, [
                {"title": "Ask", "goal": "Ask", "done_criteria": "answered", "questions": ["Your name?"]},
                {"title": "Greet", "goal": "Write GREETING.md", "done_criteria": "it exists", "capability": "cheap",
                 "depends_on": ["#1"]}])
            await records.job_answer(ask, ["Alice"], "alice")
            await records.job_accept(ask, "planner")
            await records.city_pause("alice")
            await d.tick()
            assert d.jobs == {}                                    # paused: nothing starts
            await records.city_resume()
            await d.tick()
            assert list(d.jobs) == [job_id]
            await asyncio.gather(*d.jobs.values())
            job = await records.job_get(job_id)
            assert job["status"] == "in_review", job["last_error"]
            assert "diff" not in job["report"]["verified"]          # kept apart, not in the report
            diff = await records.job_diff_get(job_id)
            assert "GREETING.md" in diff["diff"] and diff["head"] == job["report"]["verified"]["head"]
            task = json.loads((tmp_path / "projects" / "demo" / "logs" / str(job_id) / "job.json").read_text())
            assert task["answers"][0]["answers"] == [{"question": "Your name?", "answer": "Alice"}]

            # A preview of its branch: static files, no build container.
            await records.project_preview_set(pid, "", "", ".")
            assert await records.preview_request(job_id, "alice")
            await records.city_pause("alice")
            await d.tick()
            assert d.previews == {}                                # paused: no build either
            await records.city_resume()
            await d.tick()
            assert list(d.previews) == [job_id]
            await asyncio.gather(*d.previews.values())
            p = await records.preview_get(job_id)
            assert p["status"] == "ready", (p["error"], p["log"])
            assert p["head"] == job["report"]["verified"]["head"]
            built = tmp_path / "previews" / str(job_id)
            assert (built / "GREETING.md").is_file() and not (built / ".git").exists()
            assert not (tmp_path / "projects" / "demo" / "preview" / str(job_id)).exists()   # the copy is gone
            assert not [s for s in docker.created if s["Labels"]["city.role"] == "preview"]

            # A build that fails: the image is not built.
            await records.project_preview_set(pid, "npm ci", "npm run build", "dist")

            async def no_image(image):
                return False
            docker.image_exists = no_image
            await records.preview_request(job_id, "alice")
            await d.tick()
            await asyncio.gather(*d.previews.values())
            p = await records.preview_get(job_id)
            assert p["status"] == "failed" and "not built" in p["error"]

            # The project is deleted: its preview goes with the next prune.
            await records.project_delete(pid)
            await d.prune_previews()
            assert not built.exists()
        finally:
            await pool.close()

    asyncio.run(body())


def test_restart_tasks_are_run_by_the_dispatcher(pg_dsn, tmp_path):
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path))

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase9Docker(tmp_path / "aider")
        compose = {"com.docker.compose.service": "ollama", "com.docker.compose.container-number": "1"}
        docker.services = [{"Id": "ollama-1", "Labels": compose},
                           {"Id": "oneoff", "Labels": {**compose, "com.docker.compose.oneoff": "True"}},
                           {"Id": "job-1", "Labels": {**compose, "city.role": "job"}}]
        d = Dispatcher(settings, records, docker)
        try:
            t1 = await records.stask_create("restart", "alice", {"service": "ollama"})
            await d.start_restarts()
            await asyncio.gather(*d.restarts)
            assert docker.restarted == ["ollama-1"]
            assert (await records._one("SELECT status FROM security_tasks WHERE id = %s", (t1,)))["status"] == "done"
            t2 = await records.stask_create("restart", "alice", {"service": "nope"})
            await d.start_restarts()
            await asyncio.gather(*d.restarts)
            row = await records._one("SELECT status, error FROM security_tasks WHERE id = %s", (t2,))
            assert row["status"] == "failed" and "no container" in row["error"]
            t_admin = await records.stask_create("restart", "alice", {"service": "ollama"})
            await records.stask_finish(t_admin, True)
            t_watchdog = await records.stask_create("restart", "watchdog", {"service": "web"})
            assert t_watchdog is not None
            claimed = await records.stask_claim(("restart",), only_requested_by=("watchdog",))
            assert claimed["id"] == t_watchdog
            await records.stask_finish(t_watchdog, True)
            t_admin = await records.stask_create("restart", "alice", {"service": "ollama"})
            admin_restart = await records.stask_claim(("restart",), exclude_requested_by=("watchdog",))
            assert admin_restart["id"] == t_admin
        finally:
            await pool.close()

    asyncio.run(body())


def test_worker_minutes_cover_every_worker(pg_dsn, tmp_path):
    (tmp_path / "workers").mkdir()
    (tmp_path / "workers" / "fake.toml").write_text(WORKER)
    (tmp_path / "workers" / "off.toml").write_text(WORKER.replace("enabled = true", "enabled = false"))
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"))

    async def body():
        records, pool = await open_records(pg_dsn)
        d = Dispatcher(settings, records, None)
        try:
            await d.sync_workers(True)
            at = datetime.now(UTC).replace(second=0, microsecond=0)
            rows = await d.worker_minutes([(at, "service", "db", "green", 1.0, 1.0, None, None),
                                           (at, "worker", "fake", "working", 5.0, 6.0, 2.0, 100)], at)
            by = {(r[1], r[2]): r for r in rows}
            assert by[("worker", "fake")][3:6] == ("hollow", 5.0, 6.0)      # its state comes from the database
            assert by[("worker", "off")][3] == "grey" and by[("service", "db")][3] == "green"
        finally:
            await pool.close()

    asyncio.run(body())


# ---------- the website ----------

def test_the_city_page_shows_the_live_state(city9):
    c = city9
    pid = c.call(c.records.project_create, "map-site", "/srv/city/projects/map-site", None)
    c.call(c.records.project_set_repo, pid, "ready", "main")
    c.call(c.records.jobs_create, pid, [
        {"title": "First waiting job", "goal": "g", "done_criteria": "d"},
        {"title": "Second waiting job", "goal": "g", "done_criteria": "d"}])
    now = time.time()
    c.call(c.records.live_save, "live", live_snapshot(
        db={"state": "running", "health": "healthy", "moved_at": now, "rx_bps": 1200, "mem": 50 << 20,
            "mem_limit": 512 << 20, "cpu_pct": 1.5},
        ollama={"state": "exited", "exit_code": 137, "down_since": now - 120}))
    r = c.get("/city/")
    assert r.status_code == 200
    page = r.text
    live = c.get("/city/live").text
    assert 'hx-get="/city/live"' in live and "<svg" in page and "Planner" in page
    assert live.count('class="project-building"') == 1
    assert f'data-project-id="{pid}" data-count="2"' in live and "waiting jobs: 2" in live
    assert 'class="tower-window tower-window-main"' in live and 'class="robot-svg"' in live
    assert 'data-motion-toggle' in live
    assert "stopped (exit code 137)" in page and "transmitting" in page and "Local" in page
    assert c.get("/city/live").text.count('id="city-live"') == 1
    b = c.get("/city/banner").text
    assert 'role="alert"' in b and "Service ollama is stopped (exit code 137) for 2 min." in b
    # stale: the dispatcher turns red
    c.call(c.records._exec, "UPDATE live_state SET updated_at = now() - interval '30 seconds'")
    assert "not reporting" in c.get("/city/live").text                  # red at once
    assert "The dispatcher is not reporting" not in c.get("/city/banner").text   # the banner after a minute
    c.call(c.records._exec, "UPDATE live_state SET updated_at = now() - interval '90 seconds'")
    assert "The dispatcher is not reporting" in c.get("/city/banner").text
    # no session: refused
    c.cookies.clear()
    assert c.get("/city/live").status_code in (303, 401)
    assert c.get("/city/banner", headers={"hx-request": "true"}).status_code == 401


def test_banner_shows_deployments_and_open_security_tasks(city9):
    c = city9
    c.call(c.records._exec,
           "INSERT INTO patch_runs (trigger, images) VALUES ('admin', %s::jsonb)",
           ('[{"image":"city-app"}]',))
    run = c.call(c.records.patch_running)
    b = c.get("/city/banner").text
    assert "Deploying city images" in b and "city-app" in b
    assert f"/security/runs/{run['id']}" in b and 'class="activity"' in b
    c.call(c.records._exec,
           "UPDATE patch_runs SET result = 'ok', finished_at = now() WHERE id = %s",
           (run["id"],))
    assert "Deploying city images" not in c.get("/city/banner").text
    c.call(c.records._exec, "INSERT INTO security_tasks (kind, status) VALUES ('scan', 'pending')")
    b = c.get("/city/banner").text
    assert "Scan task pending" in b and "/security" in b


def test_pause_and_resume_the_city(city9):
    c = city9
    assert c.post("/city/pause", data={}).status_code == 403              # no CSRF token
    assert c.post("/city/pause", data={"csrf": c.csrf}).status_code == 303
    assert c.call(c.records.city_paused)["by"] == "alice"
    page = c.get("/city/").text
    assert "Resume the city" in page and "The city is paused by" in page
    assert "paused by alice" in c.get("/city/banner").text
    assert c.post("/city/resume", data={"csrf": c.csrf}).status_code == 303
    assert c.call(c.records.city_paused) is None and "Pause the city" in c.get("/city/").text


def test_a_service_page_and_its_restart(city9):
    c = city9
    c.call(c.records.live_save, "live", live_snapshot(db={"state": "running", "health": "healthy",
                                                          "started_at": "2026-12-07T08:00:00.5Z"}))
    c.call(c.records.live_save, "live_logs", {"db": ["ready to accept connections", "<script>x</script>"]})
    at = datetime.now(UTC).replace(second=0, microsecond=0)
    c.call(c.records.live_minutes_add, [(at - timedelta(minutes=2), "service", "db", "green", 10.0, 5.0, 1.0, 1),
                                        (at, "service", "db", "red", 0.0, 0.0, None, None)])
    r = c.get("/city/services/db")
    assert r.status_code == 200 and "ready to accept connections" in r.text and "<script>x" not in r.text
    assert 'class="band red"' in r.text and "Restart" in r.text
    assert c.get("/city/services/nope").status_code == 404
    assert c.get("/city/services/db/live").status_code == 200
    assert c.post("/city/services/db/restart", data={"csrf": c.csrf}).status_code == 303
    task = c.call(c.records.stasks_open)[0]
    assert (task["kind"], task["options"], task["requested_by"]) == ("restart", {"service": "db"}, "alice")
    r = c.post("/city/services/db/restart", data={"csrf": c.csrf})
    assert "already+waiting" in r.headers["location"]


def test_questions_are_answered_on_the_job_page(city9):
    c = city9
    pid = c.call(c.records.project_create, "site", "/srv/city/projects/site", None)
    c.call(c.records.project_set_repo, pid, "ready", "main")
    r = api(c, "POST", "/jobs", {"project": "site", "jobs": [
        {"title": "Questions for the owner", "goal": "Ask", "done_criteria": "answered",
         "questions": ["Which laptop did you test?", "What did you pay?"]}]})
    assert r.status_code == 201, r.text
    job_id = r.json()["ids"][0]
    assert api(c, "GET", f"/jobs/{job_id}").json()["questions"][0] == "Which laptop did you test?"
    assert "Questions waiting for you" in c.get("/city/").text
    page = c.get(f"/city/jobs/{job_id}").text
    assert "Questions for you" in page and 'name="answer_1"' in page
    r = c.post(f"/city/jobs/{job_id}/answer", data={"csrf": c.csrf, "answer_0": "A T480"})
    assert "Answer+every+question" in r.headers["location"]
    assert c.call(c.records.job_get, job_id)["status"] == "waiting_input"
    r = c.post(f"/city/jobs/{job_id}/answer", data={"csrf": c.csrf, "answer_0": "A T480", "answer_1": "220 euros"})
    assert r.status_code == 303
    job = c.call(c.records.job_get, job_id)
    assert job["status"] == "in_review" and job["report"]["answered_by"] == "alice"
    page = c.get(f"/city/jobs/{job_id}").text
    assert "Your answers" in page and "220 euros" in page and 'name="answer_0"' not in page
    report = api(c, "GET", f"/jobs/{job_id}").json()["report"]
    assert report["answers"][0] == {"question": "Which laptop did you test?", "answer": "A T480"}


def test_the_project_page_has_a_task_graph_and_preview_settings(city9):
    c = city9
    pid = c.call(c.records.project_create, "site", "/srv/city/projects/site", None)
    c.call(c.records.project_set_repo, pid, "ready", "main")
    a, b = c.call(c.records.jobs_create, pid, [{"title": "Inventory", "goal": "g", "done_criteria": "d"},
                                               {"title": "Review", "goal": "g", "done_criteria": "d",
                                                "depends_on": ["#1"]}])
    c.call(c.records._exec, "UPDATE git_tasks SET status = 'done' WHERE project_id = %s", (pid,))
    c.call(c.records._exec, "INSERT INTO git_tasks (kind, project_id, status, result) VALUES ('clone', %s, 'done',"
                            " %s)", (pid, json.dumps({"preview": {"framework": "Astro", "install_cmd": "npm ci",
                                                                  "build_cmd": "npm run build",
                                                                  "output_dir": "dist"}})))
    page = c.get(f"/city/projects/{pid}").text
    assert "Task graph" in page and f'href="/city/jobs/{b}"' in page and 'class="gedge"' in page
    assert "Proposed from the repository" in page and 'value="npm run build"' in page
    for bad in ({"output_dir": "../x"}, {"output_dir": "a b"}, {"install_cmd": "a\nb", "output_dir": "dist"}):
        r = c.post(f"/city/projects/{pid}/preview", data={"csrf": c.csrf, **bad})
        assert "error=" in r.headers["location"], bad
    r = c.post(f"/city/projects/{pid}/preview", data={"csrf": c.csrf, "install_cmd": "npm ci",
                                                     "build_cmd": "npm run build", "output_dir": "dist/"})
    p = c.call(c.records.project_get, pid)
    assert (p["install_cmd"], p["build_cmd"], p["output_dir"]) == ("npm ci", "npm run build", "dist")
    assert "Proposed" not in c.get(f"/city/projects/{pid}").text


def test_previews_are_served_behind_the_login_and_sandboxed(city9):
    c = city9
    pid = c.call(c.records.project_create, "site", "/srv/city/projects/site", None)
    job_id = c.call(c.records.job_create, pid, "Change", "g")
    c.call(c.records._exec, "UPDATE jobs SET branch = 'job/1-change' WHERE id = %s", (job_id,))
    preview_page = f"/city/jobs/{job_id}/preview/view"
    assert c.get(preview_page).status_code == 404                       # no preview has been built
    anon = c.__class__(c.app, base_url="https://testserver", follow_redirects=False)
    r = anon.get(preview_page)
    assert r.status_code == 303 and r.headers["location"] == "/city/"  # same admin-only access as jobs
    assert c.get(f"/city/jobs/{job_id + 1}/preview/view").status_code == 404
    page = c.get(f"/city/jobs/{job_id}").text
    assert 'id="preview"' not in page                                      # no preview settings yet
    r = c.post(f"/city/jobs/{job_id}/preview", data={"csrf": c.csrf})
    assert "preview+settings" in r.headers["location"]
    c.call(c.records.project_preview_set, pid, "", "", ".")
    assert 'id="preview"' in c.get(f"/city/jobs/{job_id}").text
    assert c.post(f"/city/jobs/{job_id}/preview", data={"csrf": c.csrf}).status_code == 303
    assert c.call(c.records.preview_get, job_id)["status"] == "pending"
    assert c.get(preview_page).status_code == 404                       # pending previews are not shown
    assert 'hx-trigger="every 3s"' in c.get(f"/city/jobs/{job_id}/preview").text

    site = c.tmp / "previews" / str(job_id)
    (site / "about").mkdir(parents=True)
    (site / "index.html").write_text("<h1>preview</h1>")
    (site / "about" / "index.html").write_text("<h1>about</h1>")
    (site / "app.css").write_text("h1{}")
    (site / "app.mjs").write_text("export const ready = true;")
    (c.tmp / "previews" / "secret.txt").write_text("no")
    assert c.call(c.records.preview_claim)["job_id"] == job_id
    c.call(c.records.preview_finish, job_id, True, "done", head="def")
    in_app = c.get(preview_page)
    assert in_app.status_code == 200
    assert f'&larr; Back to job {job_id}' in in_app.text
    frame = re.search(r"<iframe\b[^>]*>", in_app.text).group(0)
    assert f'src="/city/preview/{job_id}/"' in frame
    assert 'sandbox="allow-scripts allow-forms allow-popups allow-modals allow-downloads"' in frame
    assert "allow-same-origin" not in frame
    assert re.search(rf'href="/city/preview/{job_id}/\d+-[0-9a-f]{{40}}/" target="_blank"'
                     r' rel="noopener noreferrer">Open in browser</a>', in_app.text)
    r = c.get(f"/city/preview/{job_id}/")
    assert r.status_code == 303
    assert r.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self';" in r.headers["content-security-policy"]
    url = r.headers["location"]
    assert re.fullmatch(rf"/city/preview/{job_id}/\d+-[0-9a-f]{{40}}/", url)
    r = anon.get(url)                                                      # no cookie: the token is enough
    assert r.status_code == 200 and r.text == "<h1>preview</h1>"
    assert r.headers["content-security-policy"].startswith("sandbox ")
    csp = r.headers["content-security-policy"]
    assert re.search(r"(?:^|;)\s*frame-ancestors\s+'self'\s*(?:;|$)", csp)
    assert csp.count("frame-ancestors") == 1
    assert r.headers["referrer-policy"] == "no-referrer" and r.headers["x-frame-options"] == "SAMEORIGIN"
    for asset, media_type in (("app.css", "text/css"), ("app.mjs", "text/javascript")):
        asset_response = anon.get(url + asset)
        assert asset_response.headers["content-type"].startswith(media_type)
        assert asset_response.headers["cross-origin-resource-policy"] == "cross-origin"
        assert asset_response.headers["access-control-allow-origin"] == "*"
    assert anon.get(url + "about").status_code == 301
    assert anon.get(url + "about/").text == "<h1>about</h1>"
    assert anon.get(url + "missing.html").status_code == 404
    assert anon.get(url + "..%2Fsecret.txt").status_code == 404
    assert anon.get(url.replace(f"/{job_id}/", f"/{job_id + 1}/")).status_code == 403   # another job
    invalid = anon.get(f"/city/preview/{job_id}/123-abc/")
    assert invalid.status_code == 403
    assert invalid.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self';" in invalid.headers["content-security-policy"]
    # a framework built with $CITY_PREVIEW_BASE: its links get the signed part, binary files stay as they are
    base = f"/city/preview/{job_id}/"
    (site / "index.html").write_text(f'<link href="{base}assets/a.css"><a href="{base}about/">about</a>')
    (site / "app.js").write_text(f'const data = {{"base": "{base}"}}; const esc = "{base.replace("/", chr(92) + "/")}";')
    (site / "logo.png").write_bytes(b"\x89PNG" + base.encode())
    (site / "404.html").write_text(f'<a href="{base}">home</a>')
    signed = url
    page = anon.get(url).text
    assert page == f'<link href="{signed}assets/a.css"><a href="{signed}about/">about</a>'
    js = anon.get(url + "app.js")
    assert f'"base": "{signed}"' in js.text and signed.replace("/", "\\/") in js.text
    assert js.headers["content-type"].startswith("text/javascript")
    assert js.headers["content-length"] == str(len(js.content))
    assert anon.get(url + "logo.png").content == b"\x89PNG" + base.encode()
    missing = anon.get(url + "nope/")
    assert missing.status_code == 404 and missing.text == f'<a href="{signed}">home</a>'
    assert missing.headers["content-security-policy"].startswith("sandbox ")
    assert anon.get(f"/city/preview/{job_id}/").status_code == 303            # the start needs the login
    assert anon.get(f"/city/preview/{job_id}/").headers["location"] == "/city/"


def test_the_incident_watch_on_the_database(city9, tmp_path, monkeypatch):
    from city.security import report

    requests = tmp_path / "requests"
    requests.mkdir()
    monkeypatch.setattr(report, "REQUESTS", requests)
    c = city9
    c.call(c.records.live_save, "live", live_snapshot(web={"state": "running"},
                                                      tester={"state": "exited", "exit_code": 0,
                                                              "down_since": time.time() - 120}))
    watch = IncidentWatch(c.settings, c.records)
    assert len(c.call(watch.check)) == 1
    assert c.call(watch.check) == []
    files = list(requests.glob("*.json"))
    assert len(files) == 1
    body = json.loads(files[0].read_text())
    assert body["kind"] == "incident" and body["from"] == "tester" and "service tester is stopped" in body["message"]


def test_a_worker_image_with_old_adapter_code_takes_no_job(pg_dsn, tmp_path, monkeypatch):
    from city.dispatcher import service
    monkeypatch.setattr(service, "IMAGE_CHECK_SECONDS", 0)
    (tmp_path / "workers").mkdir()
    (tmp_path / "workers" / "local.toml").write_text(LOCAL)
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"),
                        job_memory_mb=1, memory_reserve_mb=0)

    class ImageDocker:
        def __init__(self):
            self.image, self.code, self.probes = "sha256:old", "0123456789abcdef", 0

        async def image_id(self, image):
            return self.image

        async def image_exists(self, image):
            return True

        async def network_exists(self, name):
            return True

        async def create(self, name, spec):
            assert spec["Cmd"] == ["version"]
            self.probes += 1
            return name

        async def start(self, cid):
            pass

        async def wait(self, cid, timeout=None):
            return 0

        async def logs(self, cid, tail="all"):
            return "CITY-RESULT " + json.dumps({"code": self.code}) + "\n", ""

        async def remove(self, cid):
            pass

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = ImageDocker()
        d = Dispatcher(settings, records, docker)
        try:
            await d.sync_workers(True)
            pid = await records.project_create("demo", str(tmp_path / "projects" / "demo"), None)
            await records.project_set_status(pid, "active")
            await records._exec("UPDATE projects SET repo_state = 'ready' WHERE id = %s", (pid,))
            job_id = await records.job_create(pid, "Change", "g")
            await d.start_jobs()
            w = await records.worker_by_slug("local")
            assert w["status"] == "error" and "other adapter code than the city" in w["last_error"]
            assert (await records.job_get(job_id))["status"] == "ready" and not d.jobs
            # One forced patch task was filed for city-worker-aider and remembered in city_state
            open_tasks = await records.stasks_open()
            assert len(open_tasks) == 1 and open_tasks[0]["kind"] == "patch"
            assert open_tasks[0]["options"] == {"force": True, "only": ["city-worker-aider"]}
            await d.start_jobs()
            assert docker.probes == 1                                       # one check per image build
            assert len(await records.stasks_open()) == 1                    # no duplicate task
            # rebuilt from the city's tree: a new image id, the city's code
            docker.image, docker.code = "sha256:new", service.ADAPTER_CODE
            claimed = []

            async def no_run(job, worker):
                claimed.append(job["id"])
            monkeypatch.setattr(d, "run_job", no_run)
            await d.start_jobs()
            await asyncio.gather(*d.jobs.values())
            w = await records.worker_by_slug("local")
            assert w["status"] in ("idle", "working") and docker.probes == 2 and claimed == [job_id]
        finally:
            await pool.close()

    asyncio.run(body())


def test_stale_worker_rebuild_failure_shown_on_workers_page(city9):
    c = city9
    (c.tmp / "workers" / "local.toml").write_text(LOCAL)
    from city.dispatcher import service

    async def setup_stale():
        d = Dispatcher(c.settings, c.records, None)
        await d.sync_workers(True)
        w = await c.records.worker_by_slug("local")
        await c.records.worker_set_status(
            w["id"], "error",
            "image city-worker-aider:latest has other adapter code than the city (built before the last update): "
            "docker compose --profile workers build",
        )
        rid = await c.records.patch_start("asked by dispatcher")
        await c.records.patch_update(
            rid, [{"image": "city-worker-aider", "reasons": ["forced"], "result": "rolled_back",
                   "why": "check failed: /opt/aider/bin/aider --version; the running image stays"}],
            "build log", "rolled_back",
        )
        tid = await c.records.stask_create("patch", "dispatcher", {"force": True, "only": ["city-worker-aider"]})
        await c.records.stask_finish(tid, True)
        await c.records.state_set("worker_image_rebuilds", {"images": {
            "city-worker-aider": {"hash": service.ADAPTER_CODE, "task_id": tid, "status": "failed",
                                  "error": "check failed: /opt/aider/bin/aider --version; the running image stays",
                                  "run_id": rid},
        }})
        return rid

    rid = c.call(setup_stale)
    for path in ("/city/workers", "/city/workers/cards", "/city/workers/local", "/city/workers/local/live"):
        body = c.get(path).text
        assert "Automatic rebuild failed:" in body, path
        assert "check failed: /opt/aider/bin/aider --version" in body, path
        assert f"/city/security/runs/{rid}" in body, path

    # Patch run page also renders cleanly when findings have no 'before' (first build via --image)
    rid2 = c.call(c.records.patch_start, "asked by cli")
    c.call(c.records.patch_update, rid2, [
        {"image": "city-worker-codex", "services": [], "reasons": ["not built yet"],
         "findings": {"after": {"CRITICAL": 0, "HIGH": 1}}, "result": "rolled_out"}
    ], "built", "ok")
    run_page = c.get(f"/city/security/runs/{rid2}")
    assert run_page.status_code == 200 and "0, 1" in run_page.text
