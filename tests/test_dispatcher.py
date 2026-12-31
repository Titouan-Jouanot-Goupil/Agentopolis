"""The dispatcher: safe file access, and a whole job run against PostgreSQL with a
fake Docker that runs the real git tasks and the real adapter as local processes."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from city.config import Settings
from city.dispatcher.helpers import (clean_report, job_branch, parse_task_output, read_file_safely,
                                     slugify, write_file_safely)
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg, open_records
from .test_adapter import FAKE_AIDER

REPO = Path(__file__).resolve().parents[1]
HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0


# ---------- small pieces ----------

def test_slug_and_branch():
    assert slugify("Add a README: install & usage!") == "add-a-readme-install-usage"
    assert slugify("!!!") == "job"
    assert job_branch({"id": 4, "title": "Fix the footer", "branch": None}) == "job/4-fix-the-footer"
    assert job_branch({"id": 4, "title": "x", "branch": "job/4-kept"}) == "job/4-kept"


def test_parse_task_output():
    assert parse_task_output('noise\nCITY-RESULT {"a": 1}\n') == (True, {"a": 1}, None)
    assert parse_task_output("CITY-ERROR no way\n") == (False, None, "no way")
    assert parse_task_output("")[0] is False


def test_local_model_worker_is_unavailable_without_models_network():
    class Docker:
        async def network_exists(self, name):
            assert name == "city_models"
            return False

    class Records:
        changed = None

        async def worker_set_status(self, worker_id, status, error=None):
            self.changed = (worker_id, status, error)

    records = Records()
    d = Dispatcher(Settings(), records, Docker())
    w = {"id": 7, "status": "idle", "config": {"network": "models"}}
    assert asyncio.run(d.local_model_available(w)) is False
    assert records.changed == (7, "error", "worker unavailable: local model service is not running")
    # A disabled or removed worker is skipped but keeps its status.
    records.changed = None
    for status in ("disabled", "removed"):
        assert asyncio.run(d.local_model_available({**w, "status": status})) is False
    assert records.changed is None


def test_local_model_worker_recovers_when_models_network_returns():
    class Docker:
        async def network_exists(self, name):
            return True

    class Records:
        async def worker_set_status(self, worker_id, status, error=None):
            assert (worker_id, status, error) == (7, "idle", None)

    d = Dispatcher(Settings(), Records(), Docker())
    w = {"id": 7, "status": "error", "last_error": "worker unavailable: local model service is not running",
         "config": {"network": "models"}}
    assert asyncio.run(d.local_model_available(w)) is True
    assert w["status"] == "idle" and w["last_error"] is None


def test_files_shared_with_jobs_never_follow_symlinks(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("db password")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "report.json").symlink_to(secret)
    assert read_file_safely(logs, "report.json", 1000) is None          # a planted symlink is refused
    (logs / "job.json").symlink_to(secret)
    write_file_safely(logs, "job.json", b"{}")                           # replaces the link, not its target
    assert secret.read_text() == "db password" and not (logs / "job.json").is_symlink()
    (logs / "big.json").write_bytes(b"x" * 2000)
    assert read_file_safely(logs, "big.json", 1000) is None
    os.mkfifo(logs / "fifo")
    assert read_file_safely(logs, "fifo", 1000) is None                  # no hang on a FIFO
    link_dir = tmp_path / "linkdir"
    link_dir.symlink_to(logs)
    assert read_file_safely(link_dir, "big.json", 5000) is None


def test_clean_report_keeps_known_bounded_fields():
    raw = json.dumps({"outcome": "changes", "summary": "s" * 50_000, "exit_code": 0, "evil": "<script>",
                      "questions": ["q"] * 50, "commits": True}).encode()
    r = clean_report(raw)
    assert r["outcome"] == "changes" and len(r["summary"]) == 20_000 and "evil" not in r
    assert len(r["questions"]) == 20 and "commits" not in r
    assert clean_report(b"not json")["outcome"] == "error"
    assert clean_report(None) is None


# ---------- a whole run ----------

class FakeDocker:
    """Runs git and job 'containers' as local processes, mapping their mounts."""

    def __init__(self, fake_aider: Path):
        self.fake_aider = fake_aider
        self.procs: dict[str, dict] = {}
        self.created: list[dict] = []

    async def list(self, label):
        return []

    async def image_exists(self, image):
        return True

    async def image_id(self, image):
        return f"sha256:{image}"

    async def network_exists(self, name):        # the optional models network is up
        return True

    async def create(self, name, spec):
        self.created.append(spec)
        self.procs[name] = {"spec": spec, "out": "", "err": ""}
        return name

    async def start(self, cid):
        spec = self.procs[cid]["spec"]
        env = dict(e.split("=", 1) for e in spec["Env"])
        env.update(PATH=os.environ["PATH"], PYTHONPATH=str(REPO), GIT_CONFIG_GLOBAL="/dev/null")
        if spec["Labels"]["city.role"] == "git":
            cmd = [sys.executable, "-m", "city.projects.gittask"]
        elif spec["Labels"]["city.role"] == "probe":           # the adapter code check: this repo's adapters
            cmd = [sys.executable, "-m", "city.adapters", *spec["Cmd"]]
            env["HOME"] = str(self.fake_aider.parent / "probe-home")
        else:
            binds = {b.split(":")[1]: b.split(":")[0] for b in spec["HostConfig"]["Binds"]}
            env.update(CITY_WORK=binds["/work"], CITY_LOGS=binds["/logs"], CITY_AIDER_BIN=f"{sys.executable} {self.fake_aider}",
                       HOME=binds["/logs"] + "/../home")
            cmd = [sys.executable, "-m", "city.adapters"]
        cwd = env.get("CITY_WORK", "/")
        self.procs[cid]["proc"] = await asyncio.create_subprocess_exec(
            *cmd, env=env, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

    async def wait(self, cid, timeout=None):
        p = self.procs[cid]
        out, err = await p["proc"].communicate()
        p["out"], p["err"] = out.decode(), err.decode()
        return p["proc"].returncode

    async def logs(self, cid, tail="all"):
        p = self.procs.get(cid, {})
        return p.get("out", ""), p.get("err", "")

    async def inspect(self, cid):
        return {"State": {"OOMKilled": False}}

    async def kill(self, cid):
        self.procs[cid]["proc"].kill()

    async def remove(self, cid):
        pass


WORKER = """
name = "Fake local"
adapter = "aider"
capabilities = ["cheap", "code"]
max_running = 1
enabled = true
[cost]
class = "free"
[model]
name = "ollama_chat/fake"
"""


@needs_pg
@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_job_runs_in_its_own_container_and_writes_a_report(pg_dsn, tmp_path):
    (tmp_path / "workers").mkdir()
    (tmp_path / "workers" / "fake.toml").write_text(WORKER)
    (tmp_path / "workers" / "paid.toml").write_text(WORKER.replace('class = "free"', 'class = "paid"'))
    fake = tmp_path / "aider"
    fake.write_text(FAKE_AIDER)
    fake.chmod(0o755)
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(tmp_path / "workers"),
                        job_memory_mb=1, memory_reserve_mb=0, allow_paid_workers=True)

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = FakeDocker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await records.project_create("demo", str(tmp_path / "projects" / "demo"), None)
            await records.task_create("init", {"branch": "main"}, pid)
            d.projects_root.mkdir()
            await d.tick()
            await asyncio.gather(*d.git_tasks.values())
            project = await records.project_get(pid)
            assert (project["repo_state"], project["default_branch"]) == ("ready", "main")

            workers = {w["slug"]: w for w in await records.workers_list()}
            assert workers["fake"]["status"] == "idle" and workers["fake"]["cost_class"] == "free"
            assert workers["paid"]["status"] == "locked"     # refused, even with allow_paid_workers

            job_id = await records.job_create(pid, "Greet", "Write GREETING.md", capability="cheap")
            await d.tick()
            assert d.jobs == {}                              # the project is paused: nothing claimed
            await records.project_set_status(pid, "active")
            await d.tick()
            assert list(d.jobs) == [job_id]
            await asyncio.gather(*d.jobs.values())

            job = await records.job_get(job_id)
            assert job["status"] == "in_review", job["last_error"]
            assert job["worker_name"] == "Fake local" and job["branch"] == "job/%d-greet" % job_id
            r = job["report"]
            assert r["outcome"] == "changes" and r["exit_code"] == 0
            assert r["verified"]["branch_found"] and r["verified"]["commits"] == 1
            assert [f["path"] for f in r["verified"]["files"]] == ["GREETING.md"]
            assert "fake aider: writing GREETING.md" in job["log_tail"]
            kinds = [e["kind"] for e in await records.events_for_job(job_id)]
            assert kinds[::-1] == ["created", "claimed", "started", "report"]

            job_spec = next(s for s in docker.created if s["Labels"]["city.role"] == "job")
            assert job_spec["Image"] == "city-worker-aider:latest" and job_spec["User"] == "10001:0"
            assert job_spec["HostConfig"]["NetworkMode"] == "city_models"
            assert len(job_spec["HostConfig"]["Binds"]) == 2 and job_spec["HostConfig"]["CapDrop"] == ["ALL"]
            git_specs = [s for s in docker.created if s["Labels"]["city.role"] == "git"]
            assert all(s["HostConfig"]["NetworkMode"] == "none" for s in git_specs)   # empty project: no network

            # Retry, then a restart in the middle of the run: the job goes back to ready.
            assert await records.job_retry(job_id, "Also say goodbye")
            claimed = await records.job_claim(workers["fake"]["id"], ["cheap"])
            assert claimed["id"] == job_id and claimed["attempts"] == 2
            await d.recover()
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"]) == ("ready", "reboot")

            # Deleting the project removes its folder through the dispatcher.
            await records.project_delete(pid)
            await records.task_create("delete", {"name": "demo"})
            await d.tick()
            await asyncio.gather(*d.git_tasks.values())
            assert not (tmp_path / "projects" / "demo").exists()
        finally:
            await pool.close()

    asyncio.run(body())


def test_daily_ideas_stop_at_ideas_max_open():
    """No new daily idea while ideas_max_open ideas are already open, all projects together."""
    class Records:
        created = 0

        async def project_list(self, include_archived=False):
            return [{"id": 1, "name": "p", "ideas_enabled": True, "ideas_per_day": 3, "ideas_time": "00:00"}]

        async def idea_count_today(self, project_id, start, end):
            return 0

        async def ideas_open_count(self):
            return 6 + self.created

        async def idea_context(self, project_id, topic=None):
            return [], []

        async def idea_create_once(self, project_id, fields, start, end, targeted=False):
            self.created += 1
            return 100 + self.created

    records = Records()
    d = Dispatcher(Settings(ideas_max_open=7), records, object())
    asyncio.run(d.file_ideas())
    assert records.created == 1          # 6 open + 1 filed = 7: the other two are not filed
