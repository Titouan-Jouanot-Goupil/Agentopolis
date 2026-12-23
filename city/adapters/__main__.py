"""Entry point of every worker image: python -m city.adapters [run|test|login|version]

run (the default): reads $CITY_ADAPTER, runs that adapter on /work, and always
tries to leave a report in /logs. Exit 0 when the report is written, 1 when
even that failed. A quota stop is outcome "quota" with "resets_at" (UTC, or
null when the CLI gave no time): the dispatcher puts the worker to sleep and
gives the job, with its commits, to another worker. A lost network (the
model server or the provider unreachable) is outcome "unreachable": the worker
sleeps a few minutes and the job goes back to ready. A run that reaches 85% of
its budget, or that the dispatcher asks to stop (its worker was disabled), stops
the CLI, commits, and has the model write HANDOFF.md: outcome "handoff", and the
job goes back to ready for any worker. See city/adapters/handoff.py.

test: a tiny request that checks the login, the model and the quota, in a
scratch folder: "what is 17 + 25?" for aider; for codex and antigravity, reading a random code
from a file with a shell command, so a broken command tool fails the test. login: the adapter's sign-in flow (a device
code for Codex, a Google link and a pasted code for Antigravity), saved in the worker's own volume. Both print one line
"CITY-RESULT {json}" or "CITY-ERROR message" for the dispatcher.

version: prints the hash of the image's adapter code; the dispatcher gives no job
to a worker whose image has other code than the city (built before an update).
"""

from __future__ import annotations

import json
import os
import sys
import time

from city.adapters import common, handoff
from city.adapters.common import AdapterError, progress

# Environment variables that would make a CLI bill an API instead of using a
# free login or the Pro subscription. The adapter refuses to start when one is set.
PAID_KEYS = {
    "claude": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
               "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "ANTHROPIC_PROFILE", "AWS_BEARER_TOKEN_BEDROCK"),
    "codex": ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"),
    "antigravity": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI"),
    # A personal access token or a custom model provider (bring your own key) could bill.
    "copilot": ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "COPILOT_PROVIDER_BASE_URL",
                "COPILOT_PROVIDER_API_KEY", "COPILOT_PROVIDER_BEARER_TOKEN"),
    # An xAI/Cursor API key bills; AWS credentials run the CLI's bedrock mode on an AWS account.
    "grok": ("XAI_API_KEY", "GROK_API_KEY", "CURSOR_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
             "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_BEARER_TOKEN_BEDROCK"),
    # An API key is Kiro's paid headless path; AWS credentials could bill an AWS account.
    "kiro": ("KIRO_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"),
}


def adapters() -> dict:
    from city.adapters import aider, antigravity, claude, codex, copilot, drill, grok, kiro

    return {"aider": aider, "antigravity": antigravity, "claude": claude, "codex": codex, "copilot": copilot,
            "drill": drill, "grok": grok, "kiro": kiro}


def paid_key_set(name: str) -> str | None:
    for key in PAID_KEYS.get(name, ()):
        if os.environ.get(key):
            return key
    return None


def run_budget() -> float:
    """Seconds this run may take: the worker's job_minutes, less 90 s for the
    report (CITY_RUN_SECONDS overrides it, for tests and drills)."""
    if os.environ.get("CITY_RUN_SECONDS"):
        return max(5.0, float(os.environ["CITY_RUN_SECONDS"]))
    minutes = int(os.environ.get("CITY_JOB_MINUTES", "60"))
    return float(max(60, minutes * 60 - 90))


def why_this_run(job: dict) -> str:
    if job.get("resumed_from"):
        return "resumed: " + common.RESUME_REASONS.get(job["resumed_from"], "it was stopped")
    if job.get("previous_outcome") in ("handoff", "quota"):
        return f"attempt {job.get('attempt')}, after a handoff"
    if (job.get("planner_feedback") or "").strip() and (job.get("attempt") or 1) > 1:
        return f"attempt {job.get('attempt')}, with the planner's feedback"
    return f"attempt {job.get('attempt') or 1}"


def run_job(name: str, worker: str) -> int:
    started = time.monotonic()
    report: dict = {"adapter": name, "worker": worker, "tests": "not run", "confidence": "unknown",
                    "questions": []}
    try:
        job = common.load_job()
    except AdapterError as exc:
        common.fail(str(exc))
        return 1
    report["job_id"] = job["id"]
    key = paid_key_set(name)
    if key:
        # Never bill an API: these workers use a free login or the Pro subscription only.
        report.update(outcome="error", error=f"{key} is set: the {name} adapter refuses to run")
        common.write_report(report)
        return 0
    module = adapters().get(name)
    code, lines = 1, []
    plog = handoff.ProgressLog()
    model = os.environ.get("CITY_MODEL") or getattr(module, "DEFAULT_MODEL", "default model")
    try:
        if module is None:
            raise AdapterError(f"unknown adapter {name!r}")
        progress(f"job {job['id']} attempt {job.get('attempt')}: {job['title']} ({name}, {worker})")
        common.ensure_branch(job["branch"])
        budget = run_budget()
        start = handoff.head()
        if job.get("resumed_from") or job.get("previous_outcome") in ("handoff", "quota"):
            job["pickup"] = handoff.pickup(job)
        plog.run_started(job, worker, name, model, why_this_run(job), start)
        for note in (job.get("pickup") or {}).get("notes", []):
            plog.step("pickup check: " + note)
        steps = getattr(module, "Steps", None)
        watch = handoff.Watch(budget, token_budget=job.get("token_budget"), plog=plog, start=start,
                              tokens=getattr(module, "Tokens", handoff.TokenCount)(),
                              steps=steps() if steps else None)
        code, lines, extra = module.run(job, timeout=budget, watch=watch)
        watch.check_commits()
        report.update(extra)
        model = report.get("model") or model
        if watch.tokens.total:
            report["tokens_used"] = watch.tokens.total
        stray = handoff.evict(job)          # a handoff file written during the work stays off the branch
        stop = watch.stop_reason if code != 124 else None
        last_words = report.get("summary") or common.summary_from(lines)
        if report.get("quota"):
            # The work so far is committed: the dispatcher hands the job to another worker.
            common.commit_leftovers(job["id"], "work in progress, committed when the quota ran out")
            text, by = handoff.finalize(job, None, "the worker ran out of quota", worker, model, last_words)
            report.update(outcome="quota", handoff=text[-20_000:], handoff_by=by)
            progress(f"quota reached; it resets at {report.get('resets_at') or 'an unknown time'}")
        elif report.get("unreachable") and not stop:
            # The worker lost its network: the job, its work committed, goes to a worker that has one.
            common.commit_leftovers(job["id"], "work in progress, committed when the network was lost")
            text, by = handoff.finalize(job, None, "the worker lost its network", worker, model, last_words)
            report.update(outcome="unreachable", handoff=text[-20_000:], handoff_by=by)
            progress(f"network unreachable ({report.get('unreachable_message') or 'no detail'}): handing off")
        elif stop:
            why = handoff.STOP_REASONS[stop]
            common.commit_leftovers(job["id"], f"work in progress, committed at a handoff ({why})")
            text = None
            left = watch.remaining()
            if watch.no_model:
                progress("no more model calls allowed: the city writes the handoff alone")
            elif not hasattr(module, "handoff"):
                progress(f"the {name} adapter cannot ask for a handoff: the city writes it alone")
            elif left >= handoff.MIN_MODEL_HANDOFF_S:
                progress(f"asking the model for the handoff ({int(left)} s left)")
                name_ = handoff.handoff_name(job.get("base_commit"))
                _, hlines, hquota = module.handoff(job, handoff.handoff_prompt(job, why, plog), name_, left)
                text = handoff.evict(job)
                common.commit_leftovers(job["id"], "changes made while writing the handoff")
                if hquota:                      # the quota ran out meanwhile: the worker sleeps too
                    report.update(hquota)
            else:
                progress(f"only {int(left)} s left: the city writes the handoff alone")
            text, by = handoff.finalize(job, text, why, worker, model, last_words)
            report.update(outcome="quota" if report.get("quota") else "handoff", handoff_reason=stop,
                          handoff=text[-20_000:], handoff_by=by)
        else:
            common.commit_leftovers(job["id"])
            if code == 124:
                report["outcome"] = "timeout"
            elif code != 0:
                report["outcome"] = "error"
                report.setdefault("error", f"{name} exited with code {code}")
            else:
                report.update(common.parse_final(last_words))
            if stray:
                progress("the model wrote a handoff file although it finished: left out of the branch")
        report.update(common.diff_summary(job.get("base_commit")))
        # This run's own commits: a resumed run that changed nothing says so, even
        # when the branch has the earlier workers' commits.
        report["run_commits"] = len(handoff.commits_between(start, handoff.head())) if start else None
        if "outcome" not in report:
            changed = bool(report["run_commits"]) if start else bool(report.get("commits"))
            report["outcome"] = "changes" if changed else "no_changes"
    except AdapterError as exc:
        progress(f"error: {exc}")
        report.update(outcome="error", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - always leave a report
        progress(f"unexpected error: {type(exc).__name__}: {exc}")
        report.update(outcome="error", error=f"{type(exc).__name__}: {exc}")
    report["exit_code"] = code
    report["duration_s"] = round(time.monotonic() - started)
    report["summary"] = report.get("summary") or common.summary_from(lines)
    try:
        plog.run_ended(report["outcome"], report)
    except OSError:
        pass
    try:
        common.write_report(report)
    except OSError as exc:
        common.fail(f"cannot write the report: {exc}")
        return 1
    progress(f"report written: {report['outcome']}")
    return 0


def run_task(mode: str, name: str) -> int:
    """test or login: one CITY-RESULT or CITY-ERROR line on stdout."""
    started = time.monotonic()
    try:
        common.LOGS.mkdir(parents=True, exist_ok=True)
        key = paid_key_set(name)
        if key:
            raise AdapterError(f"{key} is set: the {name} adapter refuses to run")
        module = adapters().get(name)
        if module is None:
            raise AdapterError(f"unknown adapter {name!r}")
        func = getattr(module, mode, None)
        if func is None:
            raise AdapterError(f"the {name} adapter has no {mode} step")
        result = func()
    except AdapterError as exc:
        print("CITY-ERROR " + " ".join(str(exc).split())[:2000], flush=True)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"CITY-ERROR unexpected {type(exc).__name__}: {' '.join(str(exc).split())[:1500]}", flush=True)
        return 1
    result.setdefault("seconds", round(time.monotonic() - started))
    print("CITY-RESULT " + json.dumps(result), flush=True)
    return 0 if result.get("ok", True) else 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else "run"
    os.umask(0o007)   # group 0 inside, the city user's group on the host
    os.makedirs(os.environ.get("HOME", "/tmp/home"), exist_ok=True)
    name = os.environ.get("CITY_ADAPTER", "")
    if mode == "run":
        return run_job(name, os.environ.get("CITY_WORKER", ""))
    if mode in ("test", "login"):
        return run_task(mode, name)
    if mode == "version":
        print("CITY-RESULT " + json.dumps({"code": common.code_hash()}))
        return 0
    print(f"usage: python -m city.adapters [run|test|login|version] (got {mode!r})", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
