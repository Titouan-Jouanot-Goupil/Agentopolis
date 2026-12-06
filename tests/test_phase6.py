"""Phase 6: handoffs, in the adapter. A fake aider stands in for the model: it
commits steps, prints token counts, writes HANDOFF.md when asked, and reads the
prompt it gets. The adapter runs in this process, with short budgets."""

import json
import os
import subprocess
import sys

import pytest

from city.adapters import aider, codex, common, handoff
from city.adapters import __main__ as adapter_main
from city.adapters.common import build_prompt, parse_final

from .test_adapter import job_dirs  # noqa: F401 - the fixture

pytestmark = pytest.mark.skipif(subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
                                reason="no git")

GOOD_HANDOFF = """# Handoff

## Goal + done criteria
Three steps, one file each.

## Done
Step 1 (STEP-1.md, committed).

## In progress
Nothing half-done.

## Next steps
1. Step 2: STEP-2.md.
2. Step 3: STEP-3.md.

## Decisions
One commit per step.

## Dead ends
None.

## Open questions
None.
"""

FAKE = r'''#!/usr/bin/env python3
import os, subprocess, sys, time
args = sys.argv[1:]
logs = os.environ["CITY_LOGS"]
handing_off = "--no-auto-commits" in args
msg = open(args[args.index("--message-file") + 1]).read()
with open(os.path.join(logs, "prompts.log"), "a") as f:
    f.write("--- " + ("handoff" if handing_off else "work") + " " + os.environ.get("CITY_WORKER", "") + "\n" + msg + "\n")
def commit(name, text, message):
    open(name, "w").write(text)
    subprocess.run(["git", "add", name], check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], check=True)
if handing_off:
    assert "--no-dirty-commits" in args
    name = args[args.index("--file") + 1]
    kind = os.environ.get("FAKE_HANDOFF", "good")
    open(name, "w").write("I stopped.\n" if kind == "bad" else open(os.environ["FAKE_GOOD"]).read())
    if kind == "commit":
        subprocess.run(["git", "add", name], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "handoff"], check=True)
    sys.exit(0)
mode = os.environ.get("FAKE_MODE", "finish")
if mode == "slow":
    commit("STEP-1.md", "Step 1 done.\n", "Step 1")
    print("Applied edit to STEP-1.md")
    print("Tokens: 1.2k sent, 300 received. Cost: $0.00 message, $0.00 session.", flush=True)
    open("half-done.txt", "w").write("step 2, half done\n")
    time.sleep(60)
elif mode == "steps":
    for i in range(1, 60):
        commit(f"STEP-{i}.md", f"Step {i} done.\n", f"Step {i}")
        print(f"Applied edit to STEP-{i}.md", flush=True)
        time.sleep(float(os.environ.get("FAKE_STEP_SECONDS", "0.5")))
elif mode == "idle":
    print("Done: nothing\nNot done: PART-C.md\nConfidence: low")
elif mode == "quota":
    commit("STEP-1.md", "Step 1 done.\n", "Step 1")
    print("litellm.RateLimitError: RateLimitError: rate limited. Please retry in 20m0s.")
    print("The API provider has rate limited you. Try again later or check your quotas.")
else:
    for i in (1, 2, 3):
        if not os.path.exists(f"STEP-{i}.md"):
            commit(f"STEP-{i}.md", f"Step {i} done.\n", f"Step {i}")
    worker = os.environ.get("CITY_WORKER", "")
    commit(f"FINISHED-by-{worker}.md", "checked\n", f"Check the steps ({worker})")
    print("Done: STEP-2.md and STEP-3.md")
    print("Not done: nothing")
    print("Tests: ls STEP-*.md shows 3 files")
    print("Confidence: high")
    print("Questions:")
    print("- Should there be a STEP-4.md?")
'''


@pytest.fixture
def city(job_dirs, tmp_path, monkeypatch):  # noqa: F811
    """The adapter in this process on job 3's workspace, with a fast clock."""
    work, logs, _ = job_dirs
    fake = tmp_path / "fake-aider"
    fake.write_text(FAKE)
    good = tmp_path / "good-handoff.md"
    good.write_text(GOOD_HANDOFF)
    monkeypatch.setattr(common, "WORK", work)
    monkeypatch.setattr(common, "LOGS", logs)
    monkeypatch.setattr(aider, "AIDER", [sys.executable, str(fake)])
    monkeypatch.setattr(handoff, "POLL_S", 0.1)
    monkeypatch.setattr(handoff, "MIN_HANDOFF_S", 3)
    monkeypatch.setattr(handoff, "MIN_MODEL_HANDOFF_S", 1)
    monkeypatch.setattr(handoff, "STOP_GRACE_S", 30)
    for key, value in {"CITY_LOGS": str(logs), "CITY_WORK": str(work), "CITY_MODEL": "ollama_chat/fake",
                       "CITY_WORKER": "alpha", "CITY_RUN_SECONDS": "6", "FAKE_GOOD": str(good),
                       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("CITY_EDIT_FORMAT", raising=False)
    return work, logs


def run(logs, **env):
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        assert adapter_main.run_job("aider", os.environ["CITY_WORKER"]) == 0
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return json.loads((logs / "report.json").read_text())


def git(work, *args):
    return subprocess.run(["git", "-C", str(work), *args], capture_output=True, text=True, check=True).stdout


def set_job(logs, **fields):
    job = json.loads((logs / "job.json").read_text())
    job.update(fields)
    (logs / "job.json").write_text(json.dumps(job))


def prompts(logs):
    return [p for p in (logs / "prompts.log").read_text().split("--- ") if p]


# ---------- the budget reserve, the handoff, the progress log ----------

def test_the_budget_reserve_stops_the_run_and_the_model_writes_the_handoff(city):
    work, logs = city
    set_job(logs, title="Three steps", goal="Write STEP-1.md, STEP-2.md and STEP-3.md, one commit each.",
            done_criteria="The three files exist.")
    report = run(logs, FAKE_MODE="slow")
    assert report["outcome"] == "handoff" and report["handoff_reason"] == "time"
    assert report["handoff_by"] == "model" and report["duration_s"] < 6 + 2
    assert report["tokens_used"] == 1500

    text = (logs / "HANDOFF.md").read_text()
    assert text.startswith("# Handoff") and "## Next steps\n1. Step 2" in text
    assert "## State at the handoff (checked by the city)" in text
    head = git(work, "rev-parse", "HEAD").strip()
    assert f"<!-- city-head: {head} -->" in text and "Why: the run reached 85% of its time budget" in text
    # The half-done file was committed before the handoff; the handoff itself is not on the branch.
    log = git(work, "log", "--format=%s")
    assert "work in progress, committed at a handoff" in log and "Step 1" in log
    assert not (work / "HANDOFF.md").exists() and "HANDOFF.md" not in git(work, "ls-files")
    assert (work / "half-done.txt").read_text() == "step 2, half done\n" and not git(work, "status", "--porcelain")
    assert report["commits"] == 2

    progress = (logs / "PROGRESS.md").read_text()
    assert progress.startswith("# Progress: job 3, Three steps")
    assert "## Run 1 · " in progress and "alpha (aider, ollama_chat/fake) · attempt 1" in progress
    assert "edited STEP-1.md" in progress and "commit " in progress and " Step 1 (STEP-1.md +1 −0)" in progress
    assert "stopping: the run reached 85% of its time budget" in progress
    assert "end: handoff · 2 commits since the base · 1,500 tokens" in progress

    handoff_prompt = prompts(logs)[1]
    assert handoff_prompt.startswith("handoff") and "write the handoff" in handoff_prompt
    assert "## Next steps      - in order, specific" in handoff_prompt and "do not commit" in handoff_prompt
    assert "commit " in handoff_prompt and "Step 1" in handoff_prompt     # the progress log goes with it
    assert "Handoff: written by the model" in (logs / "REPORT.md").read_text()


def test_an_incomplete_handoff_is_replaced_by_the_citys(city):
    work, logs = city
    report = run(logs, FAKE_MODE="slow", FAKE_HANDOFF="bad")
    assert report["outcome"] == "handoff" and report["handoff_by"] == "city"
    text = (logs / "HANDOFF.md").read_text()
    assert "_Written by the city, not by a model" in text and "I stopped." not in text
    assert "## Done\nThe commits on the job's branch:" in text and "Step 1 (STEP-1.md +1 −0)" in text
    assert "## State at the handoff (checked by the city)" in text


def test_a_committed_handoff_is_taken_off_the_branch(city):
    work, logs = city
    report = run(logs, FAKE_MODE="slow", FAKE_HANDOFF="commit")
    assert report["outcome"] == "handoff" and report["handoff_by"] == "model"
    assert "HANDOFF.md" not in git(work, "ls-files")
    assert "keep HANDOFF.md out of the branch" in git(work, "log", "-1", "--format=%s")
    assert "## Next steps" in (logs / "HANDOFF.md").read_text()


def test_no_time_left_for_the_model_the_city_writes_the_handoff(city, monkeypatch):
    work, logs = city
    monkeypatch.setattr(handoff, "MIN_MODEL_HANDOFF_S", 60)
    report = run(logs, FAKE_MODE="slow")
    assert report["handoff_by"] == "city" and len(prompts(logs)) == 1      # the model was not asked


def test_a_stop_request_waits_for_the_current_steps_commit(city):
    work, logs = city
    (logs / "STOP").write_text("the worker was disabled\n")
    report = run(logs, FAKE_MODE="steps", FAKE_STEP_SECONDS="0.7", CITY_RUN_SECONDS="60")
    assert report["outcome"] == "handoff" and report["handoff_reason"] == "stop"
    assert report["handoff_by"] == "model" and report["duration_s"] < 10
    progress = (logs / "PROGRESS.md").read_text()
    assert "stop requested: the worker was disabled; the worker finishes its current step" in progress
    lines = progress.splitlines()
    asked = next(i for i, ln in enumerate(lines) if "stop requested" in ln)
    stopped = next(i for i, ln in enumerate(lines) if "stopping: the city asked" in ln)
    assert any(" commit " in ln for ln in lines[asked:stopped])     # it finished the step it was on
    assert "Why: the city asked the worker to stop" in (logs / "HANDOFF.md").read_text()


def test_a_locked_worker_stops_at_once_without_a_model_call(city):
    work, logs = city
    (logs / "STOP").write_text("the worker was locked\nno-model\n")
    report = run(logs, FAKE_MODE="slow", CITY_RUN_SECONDS="60")
    assert (report["outcome"], report["handoff_reason"], report["handoff_by"]) == ("handoff", "stop", "city")
    assert report["duration_s"] < 5
    assert not (logs / "prompts.log").exists() or len(prompts(logs)) == 1    # no handoff call (maybe no call at all)
    assert "stop requested: the worker was locked; no more model calls" in (logs / "PROGRESS.md").read_text()


def test_handoff_files_never_follow_a_symlink(city, tmp_path):
    work, logs = city
    secret = tmp_path / "auth.json"
    secret.write_text("TOKEN")
    (logs / "HANDOFF.md").symlink_to(secret)
    assert handoff.pickup({"id": 3})["handoff"] == ""
    handoff.finalize({"id": 3, "title": "t", "goal": "g", "branch": "job/3-greet"}, None, "why", "w", "m")
    assert secret.read_text() == "TOKEN" and not (logs / "HANDOFF.md").is_symlink()
    (work / "HANDOFF.md").symlink_to(secret)
    assert handoff.evict({"id": 3}) is None
    assert secret.read_text() == "TOKEN" and not (work / "HANDOFF.md").exists()
    (logs / "PROGRESS.md").symlink_to(secret)
    handoff.ProgressLog().step("a step")
    assert secret.read_text() == "TOKEN" and "a step" in (logs / "PROGRESS.md").read_text()


def test_the_token_reserve(city):
    work, logs = city
    set_job(logs, token_budget=1700)                # 85% = 1445, and the fake reports 1500
    report = run(logs, FAKE_MODE="slow", CITY_RUN_SECONDS="60")
    assert report["outcome"] == "handoff" and report["handoff_reason"] == "tokens"
    assert report["duration_s"] < 10


def test_a_quota_stop_gets_the_citys_handoff(city):
    work, logs = city
    report = run(logs, FAKE_MODE="quota", CITY_RUN_SECONDS="60")
    assert report["outcome"] == "quota" and report["handoff_by"] == "city"
    text = (logs / "HANDOFF.md").read_text()
    assert "Why: the worker ran out of quota" in text and "Step 1" in text
    assert len(prompts(logs)) == 1                  # no model call after a quota


# ---------- the pickup ----------

def test_the_next_worker_picks_up_from_the_handoff(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    set_job(logs, resumed_from="handoff")
    os.environ["CITY_WORKER"] = "beta"
    report = run(logs, FAKE_MODE="finish", CITY_RUN_SECONDS="60")
    assert report["outcome"] == "changes"
    assert report["tests"] == "ls STEP-*.md shows 3 files" and report["confidence"] == "high"
    assert report["questions"] == ["Should there be a STEP-4.md?"]

    # Aider gets the short prompt: what is done, the check, and the Next steps as its task.
    prompt = prompts(logs)[-1]
    assert prompt.startswith("work beta") and "## Already done by an earlier worker (committed)" in prompt
    assert "Note: The branch is still at the commit the handoff names" in prompt
    task = prompt[prompt.index("## Your task now"):]
    assert "1. Step 2: STEP-2.md." in task and task.rstrip().endswith("Then reply with one line: what you changed.")
    assert "Confidence:" not in prompt and "## Earlier work" not in prompt
    assert "--file STEP-2.md --file STEP-3.md" in (logs / "progress.log").read_text()   # the new files it names
    progress = (logs / "PROGRESS.md").read_text()
    assert "## Run 2 · " in progress and "beta (aider, ollama_chat/fake) · resumed: its worker stopped" in progress
    assert "pickup check: The branch is still at the commit the handoff names" in progress
    assert sorted(p.name for p in work.glob("STEP-*.md")) == ["STEP-1.md", "STEP-2.md", "STEP-3.md"]


def test_a_resumed_run_that_changes_nothing_says_so(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    set_job(logs, resumed_from="handoff")
    report = run(logs, FAKE_MODE="idle", CITY_RUN_SECONDS="60")
    assert report["outcome"] == "no_changes" and report["run_commits"] == 0 and report["commits"] == 2
    assert "end: no_changes" in (logs / "PROGRESS.md").read_text()


def test_the_pickup_check_compares_the_handoff_with_the_branch(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    assert handoff.pickup({"id": 3})["notes"] == [
        f"The branch is still at the commit the handoff names ({git(work, 'rev-parse', 'HEAD')[:10]})."]
    (work / "later.txt").write_text("x\n")
    git(work, "add", "later.txt")
    git(work, "commit", "-q", "-m", "a later commit")
    (work / "dirty.txt").write_text("y\n")
    notes = handoff.pickup({"id": 3})["notes"]
    assert "1 commit made after the handoff was written" in notes[0] and "a later commit" in notes[0]
    assert notes[1].startswith("Uncommitted changes were found at the start") and "dirty.txt" in notes[1]
    text = (logs / "HANDOFF.md").read_text()
    (logs / "HANDOFF.md").write_text(text.replace(git(work, "rev-parse", "HEAD~1").strip(), "0" * 40))
    assert "no longer contains the commit the handoff names" in handoff.pickup({"id": 3})["notes"][0]


def test_a_retry_after_too_many_handoffs_still_gets_the_handoff(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    set_job(logs, attempt=2, previous_outcome="handoff", planner_feedback="Finish it.")
    run(logs, FAKE_MODE="finish", CITY_RUN_SECONDS="60")
    prompt = prompts(logs)[-1]
    assert "## Already done by an earlier worker" in prompt and "## Feedback on the previous attempt" in prompt
    assert "1. Step 2: STEP-2.md." in prompt


def test_the_prompt_ends_with_the_task_for_small_models(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    set_job(logs, resumed_from="handoff")
    run(logs, FAKE_MODE="finish", CITY_RUN_SECONDS="60")
    prompt = prompts(logs)[-1]                                                          # Aider: short
    assert "You can edit and create files, but not run commands" in prompt
    task = prompt.index("## Your task now")
    assert task > prompt.index("## Already done by an earlier worker") > prompt.index("## Goal")
    assert "Write the files now, without redoing what is done." in prompt[task:]
    assert "## The city's log" not in prompt                         # a model wrote the handoff

    job = {"id": 9, "title": "Greet", "goal": "Write GREETING.md"}
    fresh = build_prompt(job)
    assert "## Your task now" not in fresh and "not run commands" not in fresh
    assert "not run commands" in build_prompt(job, commands=False)
    assert "Confidence:" in fresh and "Confidence:" not in build_prompt(job, commands=False)


def test_a_cli_that_runs_commands_gets_the_whole_pickup(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    job = {**json.loads((logs / "job.json").read_text()), "resumed_from": "handoff", "pickup": handoff.pickup({"id": 3})}
    prompt = build_prompt(job)                                                         # Codex: long
    assert "## Earlier work on this job" in prompt and "its worker stopped and handed it off" in prompt
    assert "1. Read the handoff and the city's progress log below." in prompt
    assert "The city's check: The branch is still at the commit the handoff names" in prompt
    assert "### Handoff from the previous worker" in prompt and "1. Step 2: STEP-2.md." in prompt
    assert "### The city's progress log (latest lines)" in prompt and "## Run 1 · " in prompt
    assert "Commit after each step" in prompt
    task = prompt.index("## Your task now")
    assert task > prompt.index("### Handoff from the previous worker")
    assert "starting with the handoff's Next steps" in prompt[task:]
    assert "When the work is done, and only then" in prompt[task:]
    assert prompt.rstrip().endswith("Questions: for the planner, or none")


def test_a_city_handoff_brings_the_end_of_the_progress_log(city):
    work, logs = city
    run(logs, FAKE_MODE="quota")
    set_job(logs, resumed_from="handoff")
    run(logs, FAKE_MODE="finish", CITY_RUN_SECONDS="60")
    prompt = prompts(logs)[-1]
    assert "## The city's log of the earlier runs (end)" in prompt and "## Run 1 · " in prompt
    assert "The commits on the job's branch:" in prompt                   # the city's Done section
    assert "2. Do what is still missing, one step and one commit at a time." in prompt


def test_new_files_the_job_names_are_given_to_aider(city):
    work, logs = city
    from city.adapters import common
    (work / "notes").mkdir()
    (work / "notes" / "old.md").write_text("x\n")
    (work / "README.md").write_text("x\n")
    text = ("Create `PART-C.md`, notes/new.txt and docs/api.md; keep notes/old.md, README.md and"
            " ../escape.md, /etc/x.conf.md, .hidden.md, e.g. version 3.13 or file.handoff alone.")
    assert common.new_files_named(text) == ["PART-C.md", "notes/new.txt", "docs/api.md"]
    assert common.new_files_named(text, limit=1) == ["PART-C.md"]
    (work / "PART-C.md").write_text("")                          # created empty by Aider, left empty
    (work / "notes" / "new.txt").write_text("Filled.\n")
    (work / "STEP-0.md").write_text("")
    git(work, "add", "STEP-0.md")                                 # tracked: not ours to drop
    common.drop_empty_new_files(["PART-C.md", "notes/new.txt", "STEP-0.md", "missing.md"])
    assert not (work / "PART-C.md").exists() and (work / "notes" / "new.txt").exists()
    assert (work / "STEP-0.md").exists()


def test_a_model_handoff_keeps_the_progress_log_short(city):
    work, logs = city
    run(logs, FAKE_MODE="slow")
    (logs / "PROGRESS.md").write_text((logs / "PROGRESS.md").read_text() + "- filler line\n" * 400)
    assert len(handoff.pickup({"id": 3})["progress"]) <= handoff.PROMPT_PROGRESS_SHORT + 2
    text = (logs / "HANDOFF.md").read_text()
    (logs / "HANDOFF.md").write_text("_Written by the city, not by a model (x)_\n" + text)
    assert len(handoff.pickup({"id": 3})["progress"]) > handoff.PROMPT_PROGRESS_SHORT + 2


def test_a_finished_job_retried_does_not_get_an_old_handoff():
    job = {"id": 9, "title": "Greet", "goal": "Write GREETING.md", "base_commit": "a" * 40}
    assert "Earlier work" not in build_prompt({**job, "previous_outcome": "changes", "planner_feedback": "More."})
    assert "Earlier work" in build_prompt({**job, "previous_outcome": "quota"})
    text = build_prompt({**job, "resumed_from": "killed", "pickup": {"handoff": "", "progress": "## Run 1", "notes": []}})
    assert "No handoff was written: the earlier run was stopped without warning." in text
    assert "1. Read the city's progress log below." in text


# ---------- pieces ----------

def test_watch_reserve_points(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "LOGS", tmp_path)
    assert handoff.Watch(3510).reserve_at == pytest.approx(3510 * 0.85)         # 60-minute jobs: 85%
    assert handoff.Watch(600).reserve_at == 600 - 90                            # short: 90 s kept
    assert handoff.Watch(100).reserve_at == 50                                  # tiny: half
    assert handoff.Watch(36000).reserve_at == 36000 - 600                       # long: 10 minutes kept
    clock = [0.0]
    w = handoff.Watch(1000, clock=lambda: clock[0])
    w.check_commits = lambda: False
    assert w.tick() is None
    clock[0] = 850
    assert w.tick() == "time" and w.tick() is None                              # said once


def test_token_counts():
    t = aider.Tokens()
    for line in ["Tokens: 2.1k sent, 85 received.", "Tokens: 1.2k sent, 1.0k cache hit, 300 received. Cost: $0",
                 "Tokens: 1,500 sent, 2M received.", "no tokens here"]:
        t.feed(line)
    assert t.total == 2100 + 85 + 1200 + 300 + 1500 + 2_000_000
    c = codex.Tokens()
    for line in ["tokens used", "5,777", "done"]:
        c.feed(line)
    assert c.total == 5777
    c.feed("tokens used: 6,001")
    assert c.total == 6001


def test_codex_steps():
    s = codex.Steps()
    out = [s.feed(x) for x in ["exec", "/usr/bin/bash -lc 'git status --short' in /work", " succeeded in 12ms:",
                               "?? a.txt", "exec", "/usr/bin/bash -lc \"pytest -q\" in /work", " exited 1 in 900ms:"]]
    assert [x for x in out if x] == ["ran: git status --short → ok", "ran: pytest -q → exit 1"]
    assert aider.Steps().feed("Applied edit to src/app.py") == "edited src/app.py"


def test_parse_final():
    assert parse_final("Done: x\nTests: pytest -q, 12 passed\nConfidence: Medium, the edge case\nQuestions: none") == \
        {"tests": "pytest -q, 12 passed", "confidence": "medium"}
    assert parse_final("**Tests:** none\n**Confidence:** low\n**Questions:**\n- Why A?\n- And B?\n\nThanks.") == \
        {"tests": "none", "confidence": "low", "questions": ["Why A?", "And B?"]}
    assert parse_final("I added the file.") == {}


def test_looks_complete():
    assert handoff.looks_complete(GOOD_HANDOFF)
    assert not handoff.looks_complete("## Done\nall\n")
    assert not handoff.looks_complete(None)


def test_the_handoff_file_name_avoids_a_tracked_one(city):
    work, logs = city
    base = git(work, "rev-parse", "HEAD").strip()
    assert handoff.handoff_name(base) == "HANDOFF.md"
    (work / "HANDOFF.md").write_text("the project's own\n")
    git(work, "add", "HANDOFF.md")
    git(work, "commit", "-q", "-m", "own handoff")
    own = git(work, "rev-parse", "HEAD").strip()
    assert handoff.handoff_name(own) == "HANDOFF.city.md"
    assert handoff.evict({"id": 3, "base_commit": own}) is None
    assert (work / "HANDOFF.md").read_text() == "the project's own\n"          # never touched
