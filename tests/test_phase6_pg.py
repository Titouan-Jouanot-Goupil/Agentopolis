"""Phase 6 against PostgreSQL: the Done-when in small. A job passes from one worker
to another: Alpha is disabled mid-job, finishes its step, writes a handoff and
the job goes back to ready; Beta picks it up from the handoff and finishes it.
The real adapter runs as a local process with the fake aider of test_phase6."""

import asyncio
import json
import subprocess
import time

import pytest

from city.config import Settings
from city.dispatcher import job_runs
from city.dispatcher.service import Dispatcher

from .conftest import needs_pg, open_records
from .test_phase5_pg import Phase5Docker, run_jobs, start_city, worker_file
from .test_phase6 import FAKE, GOOD_HANDOFF

HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0
pytestmark = [needs_pg, pytest.mark.skipif(not HAS_GIT, reason="no git")]


def setup(tmp_path, workers: dict[str, str]):
    wdir = tmp_path / "workers"
    wdir.mkdir()
    for slug, name in workers.items():
        (wdir / f"{slug}.toml").write_text(worker_file(name))
    fake = tmp_path / "aider"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    good = tmp_path / "good-handoff.md"
    good.write_text(GOOD_HANDOFF)
    settings = Settings(projects_dir=str(tmp_path / "projects"), workers_dir=str(wdir),
                        job_memory_mb=1, memory_reserve_mb=0)
    return settings, fake, good


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True).stdout


def test_a_disabled_worker_hands_its_job_to_another(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setattr(job_runs, "WATCH_SECONDS", 0.3)
    settings, fake, good = setup(tmp_path, {"alpha": "Alpha", "beta": "Beta"})

    async def body():
        records, pool = await open_records(pg_dsn)
        docker = Phase5Docker(fake)
        d = Dispatcher(settings, records, docker)
        try:
            pid = await start_city(records, d, tmp_path)
            docker.env = {"alpha": {"FAKE_MODE": "steps", "FAKE_STEP_SECONDS": "1", "FAKE_GOOD": str(good)},
                          "beta": {"FAKE_MODE": "finish", "FAKE_GOOD": str(good)}}
            await records._exec("UPDATE workers SET status = 'disabled' WHERE slug = 'beta'")
            job_id = await records.job_create(pid, "Three steps", "Write STEP-1.md, STEP-2.md and STEP-3.md.",
                                              done_criteria="The three files exist, one commit each.",
                                              capability="cheap")
            await d.tick()
            task = d.jobs[job_id]
            work = tmp_path / "projects" / "demo" / "work" / str(job_id)
            logs = tmp_path / "projects" / "demo" / "logs" / str(job_id)
            deadline = time.monotonic() + 30
            while "Step 1" not in git(work, "log", "--format=%s") and time.monotonic() < deadline:
                await asyncio.sleep(0.2)

            # The admin disables Alpha mid-job: it finishes its step and hands off.
            await records._exec("UPDATE workers SET status = 'disabled' WHERE slug = 'alpha'")
            await asyncio.wait_for(task, 60)
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"], job["handoff_count"], job["attempts"]) == \
                ("ready", "handoff", 1, 1), job["last_error"]
            assert job["last_error"] == "alpha handed it off: its worker was stopped (disabled, removed or locked)"
            r = job["report"]
            assert (r["outcome"], r["handoff_reason"], r["handoff_by"]) == ("handoff", "stop", "model")
            assert "## Next steps" in r["handoff"] and r["verified"]["commits"] >= 2
            events = {e["kind"]: e["payload"] for e in await records.events_for_job(job_id)}
            assert events["stop_requested"] == {"worker": "disabled"}
            assert events["handoff"]["reason"] == "stop" and events["handoff"]["status"] == "ready"
            assert (logs / "STOP").read_text() == "the worker was disabled\n"
            assert "HANDOFF.md" not in git(work, "ls-files")
            alpha_steps = int(git(work, "rev-list", "--count", "HEAD").strip()) - 1

            # Beta comes on: it picks the job up from the handoff and finishes it.
            await records._exec("UPDATE workers SET status = 'idle' WHERE slug = 'beta'")
            assert await run_jobs(d) == 1
            job = await records.job_get(job_id)
            assert (job["status"], job["worker_slug"], job["attempts"], job["handoff_count"]) == \
                ("in_review", "beta", 1, 1)
            r = job["report"]
            assert r["outcome"] == "changes" and r["confidence"] == "high"
            assert r["verified"]["commits"] >= alpha_steps
            assert json.loads((logs / "job.json").read_text())["resumed_from"] == "handoff"
            assert not (logs / "STOP").exists()                  # removed before Beta's run
            beta_prompt = (logs / "prompts.log").read_text().split("--- work beta")[1]
            assert "## Already done by an earlier worker (committed)" in beta_prompt     # Aider: short
            assert "Note: The branch is still at the commit the handoff names" in beta_prompt
            assert "1. Step 2: STEP-2.md." in beta_prompt[beta_prompt.index("## Your task now"):]
            for i in (1, 2, 3):
                assert (work / f"STEP-{i}.md").read_text() == f"Step {i} done.\n"
            assert (work / "FINISHED-by-beta.md").exists() and r["run_commits"] >= 1
            progress = (logs / "PROGRESS.md").read_text()
            assert "## Run 1 · " in progress and "## Run 2 · " in progress and "beta (aider" in progress
            claimed = [e["payload"] for e in await records.events_for_job(job_id) if e["kind"] == "claimed"]
            assert claimed[::-1] == [{}, {"resumes": "handoff"}]          # newest first
        finally:
            await pool.close()

    asyncio.run(body())


def test_a_job_handed_off_too_often_waits_in_review(pg_dsn, tmp_path):
    settings, fake, _ = setup(tmp_path, {"alpha": "Alpha"})

    async def body():
        records, pool = await open_records(pg_dsn)
        d = Dispatcher(settings, records, Phase5Docker(fake))
        try:
            pid = await start_city(records, d, tmp_path)
            alpha = next(w for w in await records.workers_list() if w["slug"] == "alpha")
            job_id = await records.job_create(pid, "Big", "Too much for one run", capability="cheap")
            for n in range(1, job_runs.MAX_HANDOFFS + 2):
                job = await records.job_claim(alpha["id"], ["cheap"])
                assert job and job["id"] == job_id and job["attempts"] == 1
                assert job["resumed_from"] == (None if n == 1 else "handoff")
                status = await records.job_handoff(job_id, "handoff", "alpha handed it off: 85% of its time budget",
                                                   report={"outcome": "handoff", "handoff": f"run {n}"},
                                                   max_handoffs=job_runs.MAX_HANDOFFS)
                assert status == ("ready" if n <= job_runs.MAX_HANDOFFS else "in_review")
            job = await records.job_get(job_id)
            assert (job["status"], job["pause_reason"], job["handoff_count"]) == ("in_review", None, 6)
            assert job["last_error"] == ("handed off 6 times: split it into smaller jobs (alpha handed it off:"
                                         " 85% of its time budget)")
            assert job["report"] == {"outcome": "handoff", "handoff": "run 6"} and job["finished_at"] is not None
            assert await records.job_claim(alpha["id"], ["cheap"]) is None
            # The planner retries it: it runs again, and the adapter will pick up from the handoff.
            assert await records.job_retry(job_id, "Finish only step 3.")
            job = await records.job_claim(alpha["id"], ["cheap"])
            assert job["attempts"] == 2 and job["report"]["outcome"] == "handoff"
        finally:
            await pool.close()

    asyncio.run(body())
