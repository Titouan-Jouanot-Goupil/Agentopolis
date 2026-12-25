"""0.9.6 with PostgreSQL: pull requests, build checks, shared dependencies, automatic reviews."""

import asyncio
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from city.config import Settings
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg, open_records
from .test_adapter import FAKE_AIDER
from .test_dispatcher import WORKER
from .test_phase4_pg import api, city, ready_project  # noqa: F401  (fixture)
from .test_phase9_pg import Phase9Docker, setup_city
from .test_web import csrf_from, login

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = needs_pg


# ---------- records ----------

def test_records_for_reviews_builds_and_pushes(pg_dsn):
    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            pid = await records.project_create("site", "/srv/city/projects/site", "https://github.com/o/r.git")
            await records.project_set_repo(pid, "ready", "main")
            a, b = await records.jobs_create(pid, [{"title": "A", "goal": "g", "done_criteria": "d"},
                                                   {"title": "B", "goal": "g", "done_criteria": "d"}])
            for j in (a, b):
                await records._exec("UPDATE jobs SET status = 'in_review', branch = %s WHERE id = %s", (f"job/{j}", j))
            await records.preview_request(b, "city")                 # b's build check waits
            assert [j["id"] for j in await records.jobs_awaiting_review()] == [a]
            job = await records.job_get(b)
            assert job["build_status"] == "pending" and job["build_requested_by"] == "city"
            await records.preview_finish(b, False, "log", "the build failed")
            assert [j["id"] for j in await records.jobs_awaiting_review()] == [a, b]

            r1 = await records.review_start([a, b])
            assert (await records.review_last())["id"] == r1
            assert await records.reviews_since(datetime.now(UTC) - timedelta(hours=1)) == 1
            await records.review_finish(r1, "limit", "x", error="limit", sleep_until=datetime.now(UTC) + timedelta(hours=2))
            assert await records.reviews_since(datetime.now(UTC) - timedelta(hours=1)) == 0   # a limit is no run
            assert (await records.review_last(("done", "failed"))) is None
            r2 = await records.review_start([a])
            assert [r["id"] for r in await records.reviews_interrupted()] == [r2]
            assert (await records.review_last(("done", "failed")))["id"] == r2
            assert await records.reviews_prune(keep=1) == 1

            assert not (await records.project_get(pid))["allow_pull_requests"]
            await records.project_set_pull_requests(pid, True)
            assert (await records.project_get(pid))["allow_pull_requests"]
            t = await records.task_create("push", {"title": "T"}, pid)
            assert (await records.task_open(pid, "push"))["id"] == t
            assert [x["id"] for x in await records.tasks_recent(pid, "push")] == [t]
            assert await records.task_latest(pid) is None             # the repo partial shows clones only
        finally:
            await pool.close()

    asyncio.run(body())


# ---------- the planner's API ----------

def test_pull_requests_are_off_until_the_admin_turns_them_on(city):  # noqa: F811
    c = city
    pid = c.call(c.records.project_create, "site", "/srv/city/projects/site", "git@gitlab.com:o/r.git")
    c.call(c.records.project_set_repo, pid, "ready", "main")
    body = {"title": "Restyle the site", "description": "What and why"}
    r = api(c, "POST", "/projects/site/pull-requests", body)
    assert r.status_code == 403 and "off" in r.json()["error"]
    c.call(c.records.project_set_pull_requests, pid, True)
    r = api(c, "POST", "/projects/site/pull-requests", body)
    assert r.status_code == 409 and "credential" in r.json()["error"]
    c.call(c.records.project_set_credential, pid, "deploy")
    for bad in ({"title": ""}, {"title": "T", "branch": "a..b"}, {"title": "T", "source": "-x"},
                {"title": "T", "branch": "main"}, {"title": "T", "branch": "agentopolis/main"}):
        assert api(c, "POST", "/projects/site/pull-requests", bad).status_code == 400, bad
    r = api(c, "POST", "/projects/site/pull-requests", body)
    assert r.status_code == 202 and r.json()["branch"] == "agentopolis/restyle-the-site"
    tid = r.json()["task_id"]
    assert api(c, "POST", "/projects/site/pull-requests", body).status_code == 409    # one at a time
    task = api(c, "GET", f"/tasks/{tid}").json()
    assert task["kind"] == "push" and task["status"] == "pending"
    assert api(c, "GET", "/tasks/99999").status_code == 404
    p = api(c, "GET", "/projects").json()["projects"][0]
    assert p["allow_pull_requests"] and p["pull_requests"] and not p["build_check"]


def test_builds_show_in_the_report_and_can_be_asked_again(city):  # noqa: F811
    c = city
    pid = ready_project(c)
    jid = api(c, "POST", "/jobs", {"project": "site", "jobs": [{"title": "T", "goal": "g", "done_criteria": "d"}]}
              ).json()["ids"][0]
    r = api(c, "POST", f"/jobs/{jid}/build")
    assert r.status_code == 409 and "build settings" in r.json()["error"]
    c.call(c.records.project_preview_set, pid, "npm ci", "npm run build", "out")
    assert api(c, "POST", f"/jobs/{jid}/build").status_code == 409                  # no branch yet
    c.call(c.records._exec, "UPDATE jobs SET branch = 'job/x' WHERE id = %s", (jid,))
    assert api(c, "POST", f"/jobs/{jid}/build").status_code == 202
    assert api(c, "POST", f"/jobs/{jid}/build").status_code == 409                  # already waiting
    c.call(c.records.preview_claim)
    c.call(c.records.preview_finish, jid, False, "line\nType error: x is not a string", "the build failed (exit code 1)",
           head="a" * 40)
    rep = api(c, "GET", f"/jobs/{jid}").json()
    assert rep["build"]["status"] == "failed" and "Type error" in rep["build"]["log_tail"]
    assert rep["build"]["commit"] == "a" * 12 and rep["build"]["requested_by"] == "planner"
    assert api(c, "GET", "/jobs").json()["jobs"][0]["build"] == "failed"
    rid = c.call(c.records.review_start, [jid])
    c.call(c.records.review_finish, rid, "done", "Accepted nothing.", turns=4)
    runs = api(c, "GET", "/reviews").json()["reviews"]
    assert runs[0]["status"] == "done" and runs[0]["jobs"] == [jid] and runs[0]["summary"] == "Accepted nothing."


# ---------- the website ----------

def test_the_admin_turns_pull_requests_on_and_sees_the_reviews(city):  # noqa: F811
    c = city
    assert login(c).status_code == 303
    csrf = csrf_from(c.get("/city/projects"))
    pid = c.call(c.records.project_create, "site", "/srv/city/projects/site", "https://github.com/o/r.git")
    c.call(c.records.project_set_repo, pid, "ready", "main")
    page = c.get(f"/city/projects/{pid}").text
    assert "Pull requests" in page and "Turn on" in page
    r = c.post(f"/city/projects/{pid}/pull-requests", data={"csrf": csrf, "allow": "on"})
    assert "credential" in r.headers["location"]                                  # no credential: refused
    c.call(c.records.project_set_credential, pid, "token")
    c.post(f"/city/projects/{pid}/pull-requests", data={"csrf": csrf, "allow": "on"})
    assert c.call(c.records.project_get, pid)["allow_pull_requests"]
    tid = c.call(c.records.task_create, "push", {"title": "Restyle"}, pid)
    c.call(c.records.task_finish, tid, True, "", {"pull_request": "https://github.com/o/r/pull/3"}, None)
    page = c.get(f"/city/projects/{pid}").text
    assert "Turn off" in page and 'href="https://github.com/o/r/pull/3"' in page and "Restyle" in page
    c.post(f"/city/projects/{pid}/pull-requests", data={"csrf": csrf, "allow": "off"})
    assert not c.call(c.records.project_get, pid)["allow_pull_requests"]

    rid = c.call(c.records.review_start, [5, 6])
    c.call(c.records.review_finish, rid, "limit", "", error="hit your session limit",
           sleep_until=datetime.now(UTC) + timedelta(hours=1))
    page = c.get("/city/planner").text
    assert "Automatic reviews" in page and "sleeps until" in page and 'href="/city/jobs/6"' in page


# ---------- the dispatcher ----------

class AutoDocker(Phase9Docker):
    """Also fakes the dependency install, the planner container, docker exec and the review container."""

    def __init__(self, fake_aider):
        super().__init__(fake_aider)
        self.execs: list[list[str]] = []
        self.answers = {"idle": (0, "idle\n", ""),
                        "review": (0, 'CITY-RESULT {"status": "done", "summary": "Accepted.", "turns": 3}\n', "")}
        self.planner_up = True
        self.connected: list[tuple[str, str]] = []

    async def network_connect(self, network, cid):
        self.connected.append((network, cid))

    async def start(self, cid):
        spec = self.procs[cid]["spec"]
        if spec["Labels"]["city.role"] == "review":
            self.execs.append(["python", "-m", "city.planner", *spec["Cmd"]])
            self.procs[cid]["proc"] = await asyncio.create_subprocess_exec(
                "printf", "%s", self.answers["review"][1], stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            return
        if spec["Labels"]["city.role"] == "deps":
            binds = {b.split(":")[1]: b.split(":")[0] for b in spec["HostConfig"]["Binds"]}
            for w in (".cache", ".vite"):
                (Path(binds["/deps"]) / "node_modules" / w).mkdir(parents=True, exist_ok=True)
            self.procs[cid]["proc"] = await asyncio.create_subprocess_exec(
                "echo", "CITY-DEPS-OK", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            return
        await super().start(cid)

    async def service_containers(self, project, service, all_=False):
        return [{"Id": f"{service}-cid"}] if self.planner_up else []

    async def exec_run(self, cid, cmd, *, user="", sink=None, timeout=3600):
        self.execs.append(cmd)
        return self.answers[cmd[3]]


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_jobs_get_the_shared_install_and_a_build_check(pg_dsn, tmp_path):
    (tmp_path / "workers").mkdir()
    (tmp_path / "workers" / "fake.toml").write_text(WORKER)
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER)
    fake.chmod(0o755)
    (tmp_path / "previews").mkdir()
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"),
                        job_memory_mb=1, memory_reserve_mb=0, preview_memory_mb=512,
                        previews_dir=str(tmp_path / "previews"), deps_dir=str(tmp_path / "deps"))

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = AutoDocker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await setup_city(records, d, tmp_path)
            repo = tmp_path / "projects" / "demo" / "repo"
            (repo / "package.json").write_text('{"name": "demo", "scripts": {"build": "echo built"}}')
            (repo / "package-lock.json").write_text("{}")
            env = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "PATH": "/usr/bin:/bin"}
            subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
            subprocess.run(["git", "commit", "-qm", "package"], cwd=repo, env=env, check=True)
            await records.project_preview_set(pid, "npm ci", "npm run build", "out")
            (job_id,) = await records.jobs_create(pid, [{"title": "Greet", "goal": "Write GREETING.md",
                                                         "done_criteria": "it exists", "capability": "cheap"}])
            await d.tick()
            await asyncio.gather(*d.jobs.values())
            job = await records.job_get(job_id)
            assert job["status"] == "in_review", job["last_error"]

            installs = [s for s in docker.created if s["Labels"]["city.role"] == "deps"]
            assert len(installs) == 1 and installs[0]["HostConfig"]["NetworkMode"] == "city_egress"
            spec = next(s for s in docker.created if s["Labels"]["city.role"] == "job")
            assert any(b.endswith(":/work/node_modules:ro") for b in spec["HostConfig"]["Binds"])
            assert "/work/node_modules/.cache" in spec["HostConfig"]["Tmpfs"]
            assert any(e.startswith("npm_config_cache=") for e in spec["Env"])
            task = json.loads((tmp_path / "projects" / "demo" / "logs" / str(job_id) / "job.json").read_text())
            assert task["build"] == {"node_modules": True, "build_cmd": "npm run build"}
            assert d.deps_in_use == {}                                   # released when the run ended
            assert (await records.preview_get(job_id))["requested_by"] == "city"   # the build check

            # The build check: the same install, read-only, and no internet for the build.
            await d.tick()
            await asyncio.gather(*d.previews.values())
            builds = [s for s in docker.created if s["Labels"]["city.role"] == "preview"]
            assert len(builds) == 1 and builds[0]["HostConfig"]["NetworkMode"] == "none"
            assert any(b.endswith(":/src/node_modules:ro") for b in builds[0]["HostConfig"]["Binds"])
            assert builds[0]["Cmd"] == ["sh", "-c", "( npm run build )"]
            assert len([s for s in docker.created if s["Labels"]["city.role"] == "deps"]) == 1   # installed once
        finally:
            await pool.close()

    asyncio.run(body())


def test_automatic_reviews_start_when_jobs_reach_review(pg_dsn, tmp_path):
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"),
                        planner_review_minutes=30, planner_reviews_per_day=2)

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = AutoDocker(tmp_path / "aider")
        d = Dispatcher(settings, records, docker)

        async def check():
            d._review_checked = 0.0
            await d.maybe_review()
            if d.review_task:
                await d.review_task

        try:
            pid = await records.project_create("site", "/srv/city/projects/site", None)
            (a,) = await records.jobs_create(pid, [{"title": "A", "goal": "g", "done_criteria": "d"}])
            await check()
            assert docker.execs == []                                    # nothing in review
            await records._exec("UPDATE jobs SET status = 'in_review', updated_at = now() WHERE id = %s", (a,))
            await records.preview_request(a, "city")
            await check()
            assert docker.execs == []                                    # its build check still waits
            await records.preview_claim()
            await records.preview_finish(a, True, "")

            docker.answers["idle"] = (1, "busy: the admin used the planner 2 min ago\n", "")
            await check()
            assert [c[3] for c in docker.execs] == ["idle"] and await records.reviews_recent() == []
            docker.answers["idle"] = (0, "idle\n", "")
            await check()
            run = (await records.reviews_recent())[0]
            assert run["status"] == "done" and run["jobs"] == [a] and run["turns"] == 3
            review_cmd = docker.execs[-1]
            assert review_cmd[:4] == ["python", "-m", "city.planner", "review"] and f"{a}" in review_cmd
            # Its own container: the planner's login volume and the projects, never the city's access.
            spec = next(s for s in docker.created if s["Labels"]["city.role"] == "review")
            dumped = json.dumps(spec)
            assert "docker.sock" not in dumped and "/srv/city/app" not in dumped and "city_push_key" not in dumped
            assert spec["Image"] == "city-planner:latest" and spec["User"] == "10001:0"
            assert spec["HostConfig"]["Mounts"] == [{"Type": "volume", "Source": "city_planner-home",
                                                     "Target": "/home/planner", "ReadOnly": False}]
            assert sorted(b.split(":")[1] for b in spec["HostConfig"]["Binds"]) == \
                sorted([settings.projects_dir, "/run/secrets/planner_token"])
            assert spec["HostConfig"]["NetworkMode"] == "city_egress" and docker.connected[-1][0] == "city_planner"
            assert spec["HostConfig"]["Tmpfs"]["/tmp"].startswith("rw,exec,")
            assert spec["HostConfig"]["ReadonlyRootfs"] and spec["HostConfig"]["CapDrop"] == ["ALL"]

            # The same job, still in review: no new run. A new one: only after the gap.
            n = len(docker.execs)
            await check()
            assert len(docker.execs) == n
            (b,) = await records.jobs_create(pid, [{"title": "B", "goal": "g", "done_criteria": "d"}])
            await records._exec("UPDATE jobs SET status = 'in_review', updated_at = now() WHERE id = %s", (b,))
            await check()
            assert len(docker.execs) == n                                # within planner_review_minutes
            await records._exec("UPDATE planner_reviews SET started_at = now() - interval '1 hour'")

            # A limit: the run sleeps until the reset, and the jobs are taken after it.
            resets = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
            docker.answers["review"] = (0, 'CITY-RESULT {"status": "limit", "resets_at": "%s"}\n' % resets, "")
            await check()
            run = (await records.reviews_recent())[0]
            assert run["status"] == "limit" and run["sleep_until"] > datetime.now(UTC) + timedelta(minutes=110)
            n = len(docker.execs)
            await records._exec("UPDATE planner_reviews SET started_at = now() - interval '1 hour'")
            await check()
            assert len(docker.execs) == n                                # sleeping
            await records._exec("UPDATE planner_reviews SET sleep_until = now() - interval '1 minute'")
            docker.answers["review"] = (0, "no result line\n", "")
            await check()
            run = (await records.reviews_recent())[0]
            assert run["status"] == "failed" and set(run["jobs"]) == {a, b}   # b was still new after the limit

            # The daily cap (2 runs in 24 hours), the off switch; no planner container: no session, so idle.
            await records._exec("UPDATE planner_reviews SET started_at = now() - interval '1 hour'")
            (c,) = await records.jobs_create(pid, [{"title": "C", "goal": "g", "done_criteria": "d"}])
            await records._exec("UPDATE jobs SET status = 'in_review', updated_at = now() WHERE id = %s", (c,))
            n = len(docker.execs)
            await check()
            assert len(docker.execs) == n
            await records._exec("UPDATE planner_reviews SET started_at = now() - interval '2 days'")
            settings.planner_auto_review = False
            await check()
            assert len(docker.execs) == n
            settings.planner_auto_review = True
            docker.planner_up = False
            await check()
            assert [c[3] for c in docker.execs[n:]] == ["review"]           # no idle check without a planner

            # An audit day whose audit has started: neither the gap nor the daily cap holds.
            from city import audits
            settings.planner_reviews_per_day = 1
            for title in "DE":
                (j,) = await records.jobs_create(pid, [{"title": title, "goal": "g", "done_criteria": "d"}])
                await records._exec("UPDATE jobs SET status = 'in_review', updated_at = now() WHERE id = %s", (j,))
                n = len(docker.execs)
                await check()
                assert len(docker.execs) == n                                # an ordinary day: the gap
                await records.state_set(audits.LAST_KEY, {"date": datetime.now(UTC).date().isoformat()})
                await check()
                assert docker.execs[-1][3] == "review" and len(docker.execs) == n + 1
                await records.state_set(audits.LAST_KEY, {})
            # The day after, the audit day's runs do not use up the cap.
            await records._exec("UPDATE planner_reviews SET started_at = now() - interval '1 hour'")
            (j,) = await records.jobs_create(pid, [{"title": "F", "goal": "g", "done_criteria": "d"}])
            await records._exec("UPDATE jobs SET status = 'in_review', updated_at = now() WHERE id = %s", (j,))
            n = len(docker.execs)
            await check()
            assert len(docker.execs) == n                                    # counted: the cap of 1 is reached
            if datetime.now(UTC).hour >= 2:                                  # an hour ago must be after midnight
                await records._exec("UPDATE planner_reviews SET started_at = date_trunc('day', now(), 'UTC')"
                                    " - interval '1 minute'")
                await records.state_set(audits.LAST_KEY,
                                        {"date": (datetime.now(UTC) - timedelta(days=1)).date().isoformat()})
                await check()
                assert len(docker.execs) == n + 1
        finally:
            await pool.close()

    asyncio.run(body())


def test_a_push_task_is_refused_or_runs_with_the_projects_credential(pg_dsn, tmp_path):
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"))

    async def body():
        records, pool = await open_records(pg_dsn)
        d = Dispatcher(settings, records, AutoDocker(tmp_path / "aider"))
        calls = []

        async def fake_git(op, spec, pdir, *, network, on_progress=None, credential=None):
            calls.append((op, spec, network, credential))
            return True, {"pushed": True, "branch": "agentopolis/x",
                          "pull_request": "https://gitlab.com/o/r/-/merge_requests/2"}, ""
        d.git = fake_git
        try:
            pid = await records.project_create("site", str(tmp_path / "projects" / "site"), "git@gitlab.com:o/r.git")
            await records.project_set_repo(pid, "ready", "main")
            t1 = await records.task_create("push", {"title": "T", "branch": "x"}, pid)
            await d._run_git_task(await records.task_claim())
            assert "off for this project" in (await records.task_get(t1))["error"] and calls == []
            await records.project_set_pull_requests(pid, True)
            await records.project_set_credential(pid, "deploy")
            t2 = await records.task_create("push", {"title": "T", "branch": "x", "description": "D"}, pid)
            await d._run_git_task(await records.task_claim())
            t = await records.task_get(t2)
            assert t["status"] == "done" and t["result"]["pull_request"].endswith("/merge_requests/2")
            op, spec, network, credential = calls[0]
            assert (op, network, credential) == ("push", True, "deploy")
            assert spec["url"] == "git@gitlab.com:o/r.git" and spec["source"] == "main" and spec["title"] == "T"
            assert spec["expect_head"] is None                           # no build settings: no build first
        finally:
            await pool.close()

    asyncio.run(body())


def test_an_audit_cut_off_by_a_restart_is_tried_again_the_same_day(pg_dsn, tmp_path):
    from city import audits

    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"))

    async def body():
        records, pool = await open_records(pg_dsn)
        try:
            now = datetime.now(UTC)
            await records.state_set(audits.LAST_KEY, {"date": now.date().isoformat(), "tries": 1})
            rid = await records.review_start([], "audit")
            await Dispatcher(settings, records, AutoDocker(tmp_path / "aider")).recover()       # the city deployed itself
            assert (await records.review_get(rid))["status"] == "failed"
            state = await records.state_get(audits.LAST_KEY)
            on = {"enabled": True}
            again = datetime.fromisoformat(state["again_at"])
            assert now + timedelta(minutes=29) < again < now + timedelta(minutes=32) and state["tries"] == 1
            assert not audits.try_again(on, state, now)
            if again.date() == now.date():                   # the last half hour of the day has no second try
                assert audits.try_again(on, state, again)
            await records.state_set(audits.LAST_KEY, {"date": now.date().isoformat(), "tries": 1})
            await records.review_start([])
            await Dispatcher(settings, records, AutoDocker(tmp_path / "aider")).recover()
            assert "again_at" not in await records.state_get(audits.LAST_KEY)                   # only an audit plans one
        finally:
            await pool.close()

    asyncio.run(body())


def test_an_audit_day_starts_one_run_once_the_admin_is_quiet(pg_dsn, tmp_path):
    from city import audits

    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"))

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = AutoDocker(tmp_path / "aider")
        d = Dispatcher(settings, records, docker)

        async def check():
            d._audit_checked = -1e9
            await d.maybe_audit()
            if d.review_task:
                await d.review_task

        async def last():
            return (await records.state_get(audits.LAST_KEY) or {}).get("date")

        try:
            today = datetime.now(UTC)
            await records.state_set(audits.STATE_KEY, audits.normalize(
                {"enabled": True, "days": [audits.WEEKDAYS[today.weekday()]], "time": "00:00", "areas": ["bugs"]}))
            docker.answers["idle"] = (1, "busy: the admin used the planner 2 min ago\n", "")
            await check()
            assert await records.reviews_recent() == [] and await last() is None      # it waits, the day stays open
            docker.answers["idle"] = (0, "idle\n", "")
            docker.answers["review"] = (0, 'CITY-RESULT {"status": "busy"}\n', "")
            await check()
            state = await records.state_get(audits.LAST_KEY)                          # a skipped run is tried again
            assert state["tries"] == 0 and audits.try_again({"enabled": True}, state, datetime.now(UTC))
            docker.answers["review"] = (0, 'CITY-RESULT {"status": "done", "summary": "3 jobs filed"}\n', "")
            await check()
            run = (await records.reviews_recent())[0]
            assert (run["kind"], run["status"], run["summary"]) == ("audit", "done", "3 jobs filed")
            assert await last() == today.date().isoformat()
            n = len(docker.execs)
            await check()
            assert len(docker.execs) == n                                            # once a day
        finally:
            await pool.close()

    asyncio.run(body())
