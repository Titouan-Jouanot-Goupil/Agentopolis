"""Entry point of every worker image: python -m city.adapters [run|test|login]

run (the default): reads $CITY_ADAPTER, runs that adapter on /work, and always
tries to leave a report in /logs. Exit 0 when the report is written, 1 when
even that failed. A quota stop is outcome "quota" with "resets_at" (UTC, or
null when the CLI gave no time): the dispatcher puts the worker to sleep and
gives the job, with its commits, to another worker.

test: a tiny request that checks the login, the model and the quota, in a
scratch folder: "what is 17 + 25?" for aider; for codex, reading a random code
from a file with a shell command, so a broken command tool fails the test. login: the adapter's sign-in flow (a device
code for Codex), saved in the worker's own volume. Both print one line
"CITY-RESULT {json}" or "CITY-ERROR message" for the dispatcher.
"""

from __future__ import annotations

import json
import os
import sys
import time

from city.adapters import common
from city.adapters.common import AdapterError, progress

# Environment variables that would make a CLI bill an API instead of using a
# free login or the Pro subscription. The adapter refuses to start when one is set.
PAID_KEYS = {
    "claude": ("ANTHROPIC_API_KEY",),
    "codex": ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"),
}


def adapters() -> dict:
    from city.adapters import aider, codex

    return {"aider": aider, "codex": codex}


def paid_key_set(name: str) -> str | None:
    for key in PAID_KEYS.get(name, ()):
        if os.environ.get(key):
            return key
    return None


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
    try:
        if module is None:
            raise AdapterError(f"unknown adapter {name!r}")
        progress(f"job {job['id']} attempt {job.get('attempt')}: {job['title']} ({name}, {worker})")
        common.ensure_branch(job["branch"])
        minutes = int(os.environ.get("CITY_JOB_MINUTES", "60"))
        code, lines, extra = module.run(job, timeout=max(60, minutes * 60 - 90))
        report.update(extra)
        common.commit_leftovers(job["id"])
        report.update(common.diff_summary(job.get("base_commit")))
        changed = bool(report.get("commits")) or bool(report.get("files"))
        if report.get("quota"):
            # The work so far is committed: the dispatcher hands the job to another worker.
            report["outcome"] = "quota"
            progress(f"quota reached; it resets at {report.get('resets_at') or 'an unknown time'}")
        elif code == 124:
            report["outcome"] = "timeout"
        elif code != 0:
            report["outcome"] = "error"
            report.setdefault("error", f"{name} exited with code {code}")
        else:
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
    print(f"usage: python -m city.adapters [run|test|login] (got {mode!r})", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
