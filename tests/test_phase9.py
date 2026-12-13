"""Phase 9 without a database: the live sampler, the City page's colours and
words, the banner's problems, the charts, the task graph, the diff view, the
preview links and copies, the framework guess, questions in the API, the
owner's answers in the prompt, and the incident watch."""

import asyncio
import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from city.adapters.common import build_prompt
from city.dispatcher import live
from city.dispatcher.live import LiveSampler, service_state, worker_color
from city.dispatcher.previews import PreviewError, build_script, copy_site, safe_output
from city.projects import gittask
from city.tester.incidents import IncidentWatch, current_outages
from city.web import citymap
from city.web.routes.api import check_jobs
from city.web.routes.city import preview_token, preview_token_ok

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0


# ---------- the live sampler ----------

def container(cid, service, state="running", **labels):
    return {"Id": cid * 8, "State": state, "Labels": {"com.docker.compose.project": "city",
                                                       "com.docker.compose.service": service,
                                                       "com.docker.compose.container-number": "1", **labels}}


class LiveDocker:
    def __init__(self):
        self.services = [container("a", "db"), container("b", "web"), container("c", "ollama")]
        self.jobs = [{"Id": "j" * 16, "Names": ["/city-job-7-1-abc"],
                      "Labels": {"city.role": "job", "city.job": "7", "city.worker": "local"}}]
        self.states = {"a" * 8: {"Status": "running", "Health": {"Status": "healthy", "Log": [
            {"End": "2026-12-07T10:00:01.123456789Z"}]}}, "b" * 8: {"Status": "running"},
            "c" * 8: {"Status": "running", "Health": {"Status": "unhealthy"}}}
        self.counters = {}       # cid: (rx, tx, cpu, system)

    async def list(self, label, all_=True):
        return self.jobs if label == "city.role=job" else self.services

    async def inspect(self, cid):
        return {"State": self.states.get(cid, {"Status": "exited", "ExitCode": 1}), "RestartCount": 2}

    async def stats(self, cid):
        rx, tx, cpu, system = self.counters.get(cid, (0, 0, 0, 0))
        return {"networks": {"eth0": {"rx_bytes": rx, "tx_bytes": tx}},
                "cpu_stats": {"cpu_usage": {"total_usage": cpu}, "system_cpu_usage": system},
                "memory_stats": {"usage": 300, "limit": 1000, "stats": {"inactive_file": 100}}}

    async def logs(self, cid, tail="all"):
        return "\x1b[32mready\x1b[0m\nline two\n", ""


def test_the_sampler_measures_rates_cpu_memory_and_traffic():
    d = LiveDocker()
    s = LiveSampler(d, "city", output_at=lambda job: 1234.5 if job == 7 else None)

    async def body():
        first = await s.snapshot()
        for cid in ("a" * 8, "j" * 16):
            d.counters[cid] = (10_000, 4_000, 50, 1_000)
        await asyncio.sleep(0.05)
        return first, await s.snapshot()

    first, snap = asyncio.run(body())
    assert first["services"]["db"]["rx_bps"] == 0.0 and first["services"]["db"]["cpu_pct"] is None
    db = snap["services"]["db"]
    assert db["rx_bps"] > 10_000 and db["tx_bps"] > 4_000 and db["cpu_pct"] == 5.0
    assert db["mem"] == 200 and db["mem_limit"] == 1000 and db["restarts"] == 2
    assert db["health"] == "healthy" and db["health_at"].startswith("2026-12-07T10:00:01")
    assert db["moved_at"] > time.time() - 5                    # more than 512 bytes moved
    assert "moved_at" not in snap["services"]["web"]           # nothing moved
    assert snap["services"]["ollama"]["down_since"]            # unhealthy is red
    job = snap["jobs"]["7"]
    assert job["worker"] == "local" and job["container"] == "city-job-7-1-abc" and job["output_at"] == 1234.5
    assert snap["known"] == ["db", "ollama", "web"]


def test_a_removed_service_stays_listed_as_missing_and_red():
    d = LiveDocker()
    s = LiveSampler(d, "city")
    asyncio.run(s.snapshot())
    d.services = d.services[:2]                               # ollama's container is gone
    snap = asyncio.run(s.snapshot())
    assert snap["services"]["ollama"]["state"] == "missing" and snap["services"]["ollama"]["down_since"]
    d.states["b" * 8] = {"Status": "exited", "ExitCode": 0}         # docker stop: inspect says exited
    snap = asyncio.run(s.snapshot())
    assert snap["services"]["web"]["state"] == "exited" and service_state(snap["services"]["web"]) == "red"


def test_containers_from_compose_built_images_are_no_services():
    d = LiveDocker()
    image_labels = {"com.docker.compose.project": "city", "com.docker.compose.service": "worker-codex"}
    d.services.append({"Id": "j" * 8, "State": "running", "Labels": {**image_labels, "city.role": "job"}})
    d.services.append({"Id": "s" * 8, "State": "running", "Labels": image_labels})      # no container number
    d.services.append(container("o", "web", **{"com.docker.compose.oneoff": "True"}))
    s = LiveSampler(d, "city")
    snap = asyncio.run(s.snapshot())
    assert sorted(snap["services"]) == ["db", "ollama", "web"] and snap["known"] == ["db", "ollama", "web"]


def test_a_service_missing_for_a_day_is_forgotten():
    s = LiveSampler(LiveDocker(), "city", known=["db", "ollama", "web", "old"])
    s.down_since["old"] = time.time() - live.FORGET_SECONDS - 5
    snap = asyncio.run(s.snapshot())
    assert "old" not in snap["services"] and "old" not in snap["known"]


def test_minute_rows_average_and_the_worst_state_wins():
    s = LiveSampler(LiveDocker(), "city")
    s.add_minute({"services": {"db": {"state": "running", "health": "healthy", "rx_bps": 10, "tx_bps": 2,
                                      "cpu_pct": 1.0, "mem": 100}}, "jobs": {}})
    s.add_minute({"services": {"db": {"state": "exited", "rx_bps": 30, "tx_bps": 4}},
                  "jobs": {"7": {"worker": "local", "rx_bps": 5, "tx_bps": 1, "cpu_pct": 2, "mem": 50}}})
    at = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    rows = {(r[1], r[2]): r for r in s.minute_rows(at)}
    assert rows[("service", "db")][3:] == ("red", 20.0, 3.0, 1.0, 100)
    assert rows[("worker", "local")][3:6] == ("working", 5.0, 1.0)
    assert s.minute_rows(at) == []                            # a fresh minute


def test_service_logs_are_plain_text():
    s = LiveSampler(LiveDocker(), "city")
    logs = asyncio.run(s.service_logs({"services": {"db": {"id": "aaaa"}, "gone": {"state": "missing"}}}))
    assert logs == {"db": ["ready", "line two"]}


def test_worker_colours():
    assert [worker_color(s) for s in ("working", "idle", "sleeping", "error", "disabled", "locked")] == \
        ["green", "hollow", "amber", "red", "grey", "grey"]
    assert worker_color("idle", running=1) == "green"


# ---------- the City page's view ----------

def snapshot(age=1.0, **services):
    return {"age_s": age, "known": sorted(services), "services": services, "jobs": {}, "dispatcher": {}}


def test_services_get_a_colour_and_a_word():
    now = time.time()
    v = citymap.city_view(snapshot(
        db={"state": "running", "health": "healthy", "moved_at": now - 3, "rx_bps": 2500},
        web={"state": "running", "health": "starting"},
        ollama={"state": "exited", "exit_code": 137, "down_since": now - 90},
        tester={"state": "exited", "oom": True, "down_since": now - 5},
        planner={"state": "missing", "down_since": now - 10},
        dispatcher={"state": "running", "health": "unhealthy", "down_since": now - 20}), [], {})
    by = {s["name"]: s for s in v["services"]}
    assert [s["name"] for s in v["services"]] == ["db", "web", "dispatcher", "ollama", "planner", "tester"]
    assert (by["db"]["color"], by["db"]["word"], by["db"]["transmitting"], by["db"]["rx"]) == \
        ("green", "up", True, "2.5 KB/s")
    assert (by["web"]["color"], by["web"]["word"]) == ("amber", "starting")
    assert (by["ollama"]["color"], by["ollama"]["word"], by["ollama"]["down_for"]) == \
        ("red", "stopped (exit code 137)", "1 min")
    assert by["tester"]["word"] == "killed: out of memory"
    assert by["planner"]["word"].startswith("missing") and by["dispatcher"]["word"] == "unhealthy"
    assert citymap.problems(v) == ["Service ollama is stopped (exit code 137) for 1 min."]


def test_ollama_is_omitted_when_not_configured():
    v = citymap.city_view(snapshot(db={"state": "running"}), [], {})
    assert "ollama" not in {s["name"] for s in v["services"]}


def test_a_stale_snapshot_turns_the_dispatcher_red_and_the_rest_grey():
    v = citymap.city_view(snapshot(age=7.0, db={"state": "running", "health": "healthy"}), [], {})
    by = {s["name"]: s for s in v["services"]}
    assert v["stale"] and by["db"]["color"] == "grey" and by["dispatcher"]["color"] == "red"
    assert "not reporting" in by["dispatcher"]["word"] and "7 s old" in by["dispatcher"]["word"]
    assert citymap.problems(v) == []                          # silent for 7 s: red, but no banner yet
    v = citymap.city_view(snapshot(age=75.0), [], {})
    assert citymap.problems(v)[0].startswith("The dispatcher is not reporting")
    v = citymap.city_view(None, [], {})                       # no snapshot at all: a fresh start
    assert v["stale"] and citymap.problems(v) == [] and current_outages(v, 1) == {}


def worker(**kw):
    w = {"slug": "local", "name": "Local model", "cost_class": "free", "status": "idle", "running": 0,
         "running_job": None, "status_since": datetime.now(UTC) - timedelta(minutes=3), "last_error": None,
         "capabilities": ["cheap"], "max_running": 1, "available_at": datetime.now(UTC)}
    w.update(kw)
    return w


def test_worker_species_uses_adapter_then_model():
    assert citymap.worker_species("codex") == "fox"
    assert citymap.worker_species("aider", "ollama_chat/qwen") == "turtle"
    assert citymap.worker_species("custom", "local-small") == "turtle"
    assert citymap.worker_species("custom", "remote-model") == "cat"
    assert citymap.worker_species(None, None) == "cat"


def test_worker_map_view_carries_creature_species():
    v = citymap.city_view(snapshot(), [worker(adapter="codex")], {})
    assert v["workers"][0]["species"] == "fox"


def test_workers_show_their_job_traffic_and_quiet_time():
    now = time.time()
    live = snapshot(db={"state": "running"})
    live["jobs"] = {"12": {"worker": "local", "moved_at": now - 2, "output_at": now - 400, "rx_bps": 900,
                           "tx_bps": 100, "cpu_pct": 12.5, "mem": 2048}}
    titles = {12: ("Write the price table", "step 1\nediting index.html\n")}
    v = citymap.city_view(live, [worker(status="working", running=1, running_job=12),
                                 worker(slug="codex", name="Codex", status="sleeping",
                                        available_at=datetime(2026, 12, 7, 18, 30, tzinfo=UTC)),
                                 worker(slug="gone", status="removed")], titles)
    local, codex = v["workers"]
    assert (local["color"], local["word"], local["transmitting"]) == ("green", "working", True)
    assert local["jobs"] == [{"id": 12, "title": "Write the price table", "step": "editing index.html"}]
    assert local["quiet"] == "6 min" and local["quiet_s"] > 300 and local["cpu"] == 12.5
    assert (codex["color"], codex["word"]) == ("amber", "sleeping until 18:30 UTC (quota)")
    assert v["transmitting"] == 1 and len(v["circle"]["nodes"]) == 2


def test_an_idle_worker_waits_for_a_paused_city_or_for_memory():
    v = citymap.city_view(snapshot(), [worker()], {}, city={"by": "alice"})
    assert v["workers"][0]["color"] == "amber" and "paused by alice" in v["workers"][0]["word"]
    live = snapshot()
    live["dispatcher"] = {"waiting_memory": True}
    assert citymap.city_view(live, [worker()], {}, ready_jobs=2)["workers"][0]["word"] == \
        "waiting: free memory for a job"
    assert citymap.city_view(live, [worker()], {}, ready_jobs=0)["workers"][0]["color"] == "hollow"


def test_a_worker_in_error_for_more_than_a_minute_makes_the_banner():
    since = datetime.now(UTC) - timedelta(minutes=2)
    v = citymap.city_view(snapshot(), [worker(status="error", status_since=since, last_error="login expired")], {})
    assert citymap.problems(v) == ["Worker Local model is in error for 2 min: login expired"]
    v = citymap.city_view(snapshot(), [worker(status="error", last_error="x",
                                              status_since=datetime.now(UTC) - timedelta(seconds=20))], {})
    assert citymap.problems(v) == []


def test_the_circle_puts_the_first_worker_at_the_top():
    c = citymap.circle([{"slug": str(i)} for i in range(4)])
    tops = [(n["x"], n["y"]) for n in c["nodes"]]
    assert tops[0] == (320.0, 55.0) and tops[2] == (320.0, 345.0)
    assert c["nodes"][0]["y2"] > c["nodes"][0]["y"] and c["nodes"][0]["label_y"] < c["nodes"][0]["y"]


def test_parse_docker_times_and_durations():
    assert citymap.parse_time("2026-12-07T10:00:01.123456789Z") == \
        datetime(2026, 12, 7, 10, 0, 1, 123456, tzinfo=UTC)
    assert citymap.parse_time("0001-01-01T00:00:00Z") is None and citymap.parse_time(None) is None
    assert [citymap.duration(s) for s in (5, 125, 7300, 90_000)] == ["5 s", "2 min", "2 h 1 min", "1 d 1 h"]
    assert citymap.rate(999) == "999 B/s" and citymap.rate(1_500_000) == "1.5 MB/s"


def test_the_chart_merges_runs_of_one_state():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    rows = [{"at": now - timedelta(minutes=m), "state": "green" if m > 10 else "red", "rx_bps": m, "tx_bps": 1}
            for m in range(30, 0, -1)]
    ch = citymap.chart(rows, now=now)
    assert [s["state"] for s in ch["segments"]] == ["green", "red"]
    assert ch["top"] == "30 B/s" and len(ch["rx"].split()) == 30 and not ch["empty"]
    assert citymap.chart([], now=now)["empty"]


def test_the_task_graph_puts_each_job_right_of_what_it_waits_for():
    jobs = [{"id": 1, "title": "Inventory", "status": "accepted", "depends_on": []},
            {"id": 2, "title": "Questions for the owner", "status": "waiting_input", "depends_on": [],
             "has_questions": True},
            {"id": 3, "title": "Write the price section with a long title", "status": "ready", "depends_on": [1, 2]},
            {"id": 4, "title": "Part A", "status": "claimed", "depends_on": [], "parent_id": 3,
             "worker_name": "Local"},
            {"id": 5, "title": "Review", "status": "ready", "depends_on": [3, 99]}]   # 99: not in the list
    g = citymap.task_graph(jobs)
    x = {n["id"]: n["x"] for n in g["nodes"]}
    assert x[1] == x[2] < x[3] < x[4] and x[5] == x[4]
    by = {n["id"]: n for n in g["nodes"]}
    assert by[3]["title"].endswith("…") and by[2]["questions"] and by[4]["worker"] == "Local"
    assert len(g["edges"]) == 4 and sum(e["split"] for e in g["edges"]) == 1
    assert g["width"] > 3 * citymap.NODE_W and citymap.task_graph([])["nodes"] == []


def test_diff_lines_get_classes():
    diff = "diff --git a/x b/x\nindex 1..2\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n same"
    assert [c for c, _ in citymap.diff_lines(diff)] == ["file", "meta", "meta", "meta", "hunk", "del", "add", ""]


# ---------- previews ----------

def test_preview_links_are_signed_per_job_and_expire():
    key = b"k" * 32
    exp = int(time.time()) + 60
    token = preview_token(key, 5, exp)
    assert preview_token_ok(key, 5, token)
    assert not preview_token_ok(key, 6, token)                         # another job
    assert not preview_token_ok(b"x" * 32, 5, token)                   # another key
    assert not preview_token_ok(key, 5, token[:-1] + ("0" if token[-1] != "0" else "1"))
    assert not preview_token_ok(key, 5, f"{exp + 1}-{token.split('-')[1]}")   # a later expiry, same signature
    assert not preview_token_ok(key, 5, preview_token(key, 5, exp), now=exp + 1)
    assert not preview_token_ok(key, 5, "garbage")


def test_copy_site_copies_regular_files_only(tmp_path):
    out = tmp_path / "dist"
    (out / "assets").mkdir(parents=True)
    (out / "index.html").write_text("<h1>hi</h1>")
    (out / "assets" / "app.js").write_text("x")
    (out / "node_modules").mkdir()
    (out / "node_modules" / "big.js").write_text("y")
    secret = tmp_path / "secret"
    secret.write_text("password")
    (out / "leak.txt").symlink_to(secret)
    (out / "linkdir").symlink_to(tmp_path)
    os.mkfifo(out / "pipe")
    dest = tmp_path / "previews" / "5"
    dest.parent.mkdir()
    assert copy_site(out, dest) == (2, 12)
    assert sorted(str(p.relative_to(dest)) for p in dest.rglob("*")) == ["assets", "assets/app.js", "index.html"]
    (out / "index.html").write_text("<h1>v2</h1>")
    copy_site(out, dest)                                            # replaced in one rename
    assert (dest / "index.html").read_text() == "<h1>v2</h1>"
    assert sorted(p.name for p in dest.parent.iterdir()) == ["5"]


def test_copy_site_refuses_a_site_too_big(tmp_path, monkeypatch):
    from city.dispatcher import previews

    monkeypatch.setattr(previews, "MAX_FILES", 2)
    out = tmp_path / "out"
    out.mkdir()
    for i in range(3):
        (out / f"{i}.html").write_text("x")
    with pytest.raises(PreviewError, match="too big"):
        copy_site(out, tmp_path / "7")
    assert not (tmp_path / "7").exists() and not (tmp_path / "7.new").exists()


def test_the_output_folder_stays_inside_the_copy(tmp_path):
    src = tmp_path / "src"
    (src / "dist").mkdir(parents=True)
    assert safe_output(src, "dist") == src / "dist" and safe_output(src, ".") == src / "."
    assert safe_output(src, "/dist/") == src / "dist"
    (src / "out").symlink_to(tmp_path)
    for bad in ("..", "../x", "dist/../..", "out", "missing"):
        with pytest.raises(PreviewError):
            safe_output(src, bad)


def test_build_script_joins_the_commands():
    assert build_script("npm ci", "npm run build") == "( npm ci ) && ( npm run build )"
    assert build_script("", " hugo ") == "( hugo )" and build_script("", "") == ""


def test_the_framework_guess(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    assert gittask.suggest_preview(repo) == {}
    (repo / "index.html").write_text("<h1>static</h1>")
    assert gittask.suggest_preview(repo) == {"framework": "static files", "install_cmd": "", "build_cmd": "",
                                             "output_dir": "."}
    (repo / "package.json").write_text(json.dumps({"scripts": {"build": "astro build"},
                                                   "dependencies": {"astro": "^5", "vite": "^6"}}))
    (repo / "package-lock.json").write_text("{}")
    assert gittask.suggest_preview(repo) == {"framework": "Astro", "install_cmd": "npm ci",
                                             "build_cmd": 'npm run build -- --base "$CITY_PREVIEW_BASE"',
                                             "output_dir": "dist"}
    # the base goes to the last command of the script only: here it would reach the wrong one
    (repo / "package.json").write_text(json.dumps({"scripts": {"build": "vite build && node sitemap.js"},
                                                   "devDependencies": {"vite": "^7"}}))
    assert gittask.suggest_preview(repo)["build_cmd"] == "npm run build"
    (repo / "package-lock.json").unlink()
    (repo / "pnpm-lock.yaml").write_text("")
    (repo / "package.json").write_text("not json")
    s = gittask.suggest_preview(repo)
    assert s["install_cmd"].startswith("corepack pnpm") and s["build_cmd"] == "" and s["framework"] == "Node.js"


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                   capture_output=True, env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"})


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_collect_returns_the_diff_and_export_copies_the_branch(tmp_path, monkeypatch):
    monkeypatch.setattr(gittask, "PROJECTS_ROOT", str(tmp_path))
    pdir = tmp_path / "demo"
    repo = pdir / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "index.html").write_text("<h1>old</h1>\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "start")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    work = pdir / "work" / "9"
    work.parent.mkdir()
    git(pdir, "clone", "-q", str(repo), str(work))
    git(work, "checkout", "-qb", "job/9-x")
    (work / "index.html").write_text("<h1>new \xe9</h1>\n")
    (work / "bin.dat").write_bytes(b"\xff\xfe\x00 not utf-8")
    git(work, "add", ".")
    git(work, "commit", "-qm", "change")
    res = gittask.op_collect({"project_dir": str(pdir), "job_id": 9, "branch": "job/9-x", "base_commit": base})
    assert res["branch_found"] and res["commits"] == 1 and not res["diff_truncated"]
    assert "-<h1>old</h1>" in res["diff"] and "+<h1>new \xe9</h1>" in res["diff"] and "bin.dat" in res["diff"]
    out = gittask.op_export({"project_dir": str(pdir), "job_id": 9, "branch": "job/9-x"})
    src = Path(out["dir"])
    assert out["head"] == res["head"] and (src / "index.html").read_text() == "<h1>new \xe9</h1>\n"
    assert not (src / ".git").exists() and not (pdir / "preview" / "9" / "src.tar").exists()
    with pytest.raises(gittask.TaskError, match="not in the project's repository"):
        gittask.op_export({"project_dir": str(pdir), "job_id": 10, "branch": "job/10-y"})


# ---------- questions ----------

def test_the_api_takes_questions():
    base = {"title": "Ask", "goal": "Ask the owner", "done_criteria": "answered"}
    jobs, problems = check_jobs([{**base, "questions": [" Which laptop? ", "Price paid?"]}], set())
    assert problems == [] and jobs[0]["questions"] == ["Which laptop?", "Price paid?"]
    for bad in ([], "one", [""], ["x" * 1001], [1], ["q"] * 31):
        assert check_jobs([{**base, "questions": bad}], set())[1], bad
    assert "questions" not in check_jobs([base], set())[0][0]


def test_the_owners_answers_reach_the_prompt():
    job = {"id": 3, "title": "Write the section", "goal": "Write it.", "answers": [
        {"job": 2, "title": "Questions", "answers": [{"question": "Which laptop did you buy?",
                                                      "answer": "A ThinkPad T480, 220 euros."},
                                                     {"question": "Empty?", "answer": ""}]}]}
    for commands in (True, False):
        text = build_prompt(job, commands=commands)
        assert "## Facts from the owner" in text and "A: A ThinkPad T480, 220 euros." in text
        assert "Empty?" not in text
    assert "Facts from the owner" not in build_prompt({"id": 1, "title": "t", "goal": "g"})


# ---------- incidents ----------

class FakeRecords:
    def __init__(self, live, workers=(), claims=None):
        self.live, self.workers, self.claims, self.state = live, list(workers), claims, {}

    async def workers_list(self, include_removed=True):
        return self.workers

    async def claims_paused(self):
        return self.claims

    async def live_get(self, key="live"):
        return self.live

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value


class S:
    incident_minutes = 1


def test_one_incident_report_per_outage():
    now = time.time()
    rec = FakeRecords(snapshot(db={"state": "running"}, ollama={"state": "exited", "exit_code": 1,
                                                                "down_since": now - 30}))
    sent = []
    watch = IncidentWatch(S(), rec, send=lambda m: sent.append(m) or Path("x"))
    assert asyncio.run(watch.check()) == []                       # down for 30 s only
    rec.live["services"]["ollama"]["down_since"] = now - 90
    assert len(asyncio.run(watch.check())) == 1 and "service ollama is stopped" in sent[0]
    assert asyncio.run(watch.check()) == [] and len(sent) == 1     # still the same outage
    rec.live["services"]["ollama"] = {"state": "running"}
    asyncio.run(watch.check())
    assert rec.state["incidents_open"]["open"] == {}
    assert rec.state["incidents"]["items"][0]["key"] == "service:ollama"
    rec.live["services"]["ollama"] = {"state": "exited", "exit_code": 1, "down_since": now - 120}
    asyncio.run(watch.check())
    assert len(sent) == 2                                          # a new outage, a new report


def test_no_incident_report_while_the_tester_or_a_patch_run_holds_the_queue():
    rec = FakeRecords(snapshot(web={"state": "exited", "down_since": time.time() - 300}),
                      claims={"reason": "testing", "by": "crash drills"})
    sent = []
    watch = IncidentWatch(S(), rec, send=lambda m: sent.append(m))
    asyncio.run(watch.check())
    assert sent == [] and rec.state["incidents_open"]["open"]["service:web"]["reported"] is False
    rec.claims = None                                              # the drill is over, web still down
    asyncio.run(watch.check())
    assert len(sent) == 1


def test_outages_cover_a_silent_dispatcher_and_workers_in_error():
    v = citymap.city_view(snapshot(age=90), [worker(status="error", last_error="crashed",
                                                    status_since=datetime.now(UTC) - timedelta(minutes=5))], {})
    out = current_outages(v, 1)
    assert set(out) == {"service:dispatcher", "worker:local"} and "crashed" in out["worker:local"]


def test_live_constants():
    assert live.LIVE_SECONDS == 2.0 and citymap.STALE_SECONDS + live.LIVE_SECONDS < 10


def test_service_containers_skip_containers_from_the_service_image():
    import httpx

    from city.dispatcher.docker import Docker
    compose = {"com.docker.compose.project": "city", "com.docker.compose.service": "web"}
    listed = [{"Id": "web1", "Labels": {**compose, "com.docker.compose.container-number": "1"}},
              {"Id": "git1", "Labels": {**compose, "city.role": "git"}},            # a git task on the city image
              {"Id": "run1", "Labels": {**compose, "com.docker.compose.container-number": "1",
                                        "com.docker.compose.oneoff": "True"}}]

    def answer(request):
        return httpx.Response(200, json=listed)

    async def body():
        d = Docker(transport=httpx.MockTransport(answer))
        try:
            return [c["Id"] for c in await d.service_containers("city", "web", all_=True)]
        finally:
            await d.close()

    assert asyncio.run(body()) == ["web1"]


# ---------- worker images carry the city's adapter code ----------

def test_the_adapter_reports_the_hash_of_its_code(tmp_path):
    import shutil
    import sys

    from city.adapters import common
    out = subprocess.run([sys.executable, "-m", "city.adapters", "version"], capture_output=True, text=True,
                         env={**os.environ, "HOME": str(tmp_path / "home")}, check=True).stdout
    assert out.strip() == "CITY-RESULT " + json.dumps({"code": common.code_hash()})
    copy = tmp_path / "adapters"
    shutil.copytree(Path(common.__file__).parent, copy, ignore=shutil.ignore_patterns("__pycache__"))
    assert common.code_hash(copy) == common.code_hash()
    (copy / "README.txt").write_text("not code")
    assert common.code_hash(copy) == common.code_hash()                  # only .py files count
    (copy / "common.py").write_text((copy / "common.py").read_text() + "\n# changed\n")
    assert common.code_hash(copy) != common.code_hash()


class ProbeDocker:
    """Answers the adapter code check with canned output."""

    def __init__(self, out="", err="", fail=False):
        self.out, self.err, self.fail = out, err, fail
        self.created, self.removed = [], []

    async def create(self, name, spec):
        if self.fail:
            raise OSError("daemon gone")
        self.created.append(spec)
        return name

    async def start(self, cid):
        pass

    async def wait(self, cid, timeout=None):
        return 0

    async def logs(self, cid, tail="all"):
        return self.out, self.err

    async def remove(self, cid):
        self.removed.append(cid)


def test_the_adapter_code_check_of_an_image():
    from city.config import Settings
    from city.dispatcher import service

    def verdict(docker):
        return asyncio.run(service.Dispatcher(Settings(), None, docker).adapter_code_ok("city-worker-x:latest"))

    same = ProbeDocker(out="CITY-RESULT " + json.dumps({"code": service.ADAPTER_CODE}) + "\n")
    assert verdict(same) is True
    spec = same.created[0]
    assert spec["Cmd"] == ["version"] and spec["Labels"]["city.role"] == "probe" and same.removed
    assert spec["HostConfig"]["NetworkMode"] == "none" and spec["HostConfig"]["ReadonlyRootfs"] is True
    assert verdict(ProbeDocker(out='CITY-RESULT {"code": "0123456789abcdef"}\n')) is False
    # an image older than the check itself: its adapter knows no "version" mode
    assert verdict(ProbeDocker(err="usage: python -m city.adapters [run|test|login] (got 'version')\n")) is False
    assert verdict(ProbeDocker(out="something else\n")) is None          # cannot tell: jobs still run
    assert verdict(ProbeDocker(fail=True)) is None


def test_stale_worker_image_requests_one_forced_patch_per_hash(monkeypatch):
    from city.config import Settings
    from city.dispatcher import service
    from city.workers.files import WORKER_REBUILD_KEY

    monkeypatch.setattr(service, "IMAGE_CHECK_SECONDS", 0)

    class Records:
        def __init__(self):
            self.state: dict[str, dict] = {}
            self.running_patch: dict | None = None
            self.open_patch = False
            self.tasks: list[tuple[str, str, dict]] = []
            self.statuses: list[tuple[int, str, str | None]] = []
            self.workers = [
                {"id": 1, "slug": "aider-1", "adapter": "aider", "image": "city-worker-aider:latest",
                 "status": "idle", "last_error": None, "available_at": datetime.now(UTC) - timedelta(seconds=1),
                 "cost_class": "free", "max_running": 1, "capabilities": ["code"], "config": {"network": "egress"}},
                {"id": 2, "slug": "aider-2", "adapter": "aider", "image": "city-worker-aider:latest",
                 "status": "idle", "last_error": None, "available_at": datetime.now(UTC) - timedelta(seconds=1),
                 "cost_class": "free", "max_running": 1, "capabilities": ["code"], "config": {"network": "egress"}},
                {"id": 3, "slug": "codex-1", "adapter": "codex", "image": "city-worker-codex:latest",
                 "status": "idle", "last_error": None, "available_at": datetime.now(UTC) - timedelta(seconds=1),
                 "cost_class": "free", "max_running": 1, "capabilities": ["code"], "config": {"network": "egress"}},
            ]

        async def city_paused(self):
            return None

        async def claims_paused(self):
            return None

        async def workers_list(self):
            return self.workers

        async def worker_set_status(self, wid, status, error=None):
            self.statuses.append((wid, status, error))
            for w in self.workers:
                if w["id"] == wid:
                    w["status"], w["last_error"] = status, error

        async def state_get(self, key):
            return self.state.get(key)

        async def state_set(self, key, value):
            self.state[key] = value

        async def patch_running(self):
            return self.running_patch

        async def stask_create(self, kind, requested_by, options=None):
            if self.open_patch:
                return None
            self.open_patch = True
            self.tasks.append((kind, requested_by, options))
            return len(self.tasks)

    class StaleDocker(ProbeDocker):
        async def image_id(self, image):
            return f"sha256:{image}"

    records = Records()
    d = service.Dispatcher(Settings(job_memory_mb=1, memory_reserve_mb=0), records,
                           StaleDocker(out='CITY-RESULT {"code": "0123456789abcdef"}\n'))

    # 1. First pass: aider-1 queues one forced patch for city-worker-aider; aider-2 shares the image (no duplicate);
    # codex-1 sees open_patch=True so it waits without recording its hash yet.
    asyncio.run(d.start_jobs())
    assert records.tasks == [("patch", "dispatcher", {"force": True, "only": ["city-worker-aider"]})]
    rebuilds = records.state[WORKER_REBUILD_KEY]["images"]
    assert list(rebuilds) == ["city-worker-aider"]
    assert rebuilds["city-worker-aider"]["hash"] == service.ADAPTER_CODE

    # 2. While a patch run is running (even if stask queue cleared), codex-1 still does NOT ask
    records.open_patch = False
    records.running_patch = {"id": 99}
    asyncio.run(d.start_jobs())
    assert len(records.tasks) == 1

    # 3. Once the patch run finishes, codex-1 queues once; aider still does NOT repeat
    records.running_patch = None
    asyncio.run(d.start_jobs())
    assert len(records.tasks) == 2
    assert records.tasks[1] == ("patch", "dispatcher", {"force": True, "only": ["city-worker-codex"]})

    # 4. After a failed attempt for the same hash, it STILL does not ask again
    records.open_patch = False
    records.state[WORKER_REBUILD_KEY]["images"]["city-worker-aider"]["status"] = "failed"
    records.state[WORKER_REBUILD_KEY]["images"]["city-worker-codex"]["status"] = "failed"
    asyncio.run(d.start_jobs())
    assert len(records.tasks) == 2

    # 5. When the city's adapter code hash changes, it asks again once for the new hash
    monkeypatch.setattr(service, "ADAPTER_CODE", "fedcba9876543210")
    asyncio.run(d.start_jobs())
    assert len(records.tasks) == 3
    assert records.state[WORKER_REBUILD_KEY]["images"]["city-worker-aider"]["hash"] == "fedcba9876543210"
