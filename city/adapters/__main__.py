"""Entry point of every worker image: python -m city.adapters

Reads $CITY_ADAPTER, runs that adapter on /work, and always tries to leave a
report in /logs. Exit 0 when the report is written, 1 when even that failed.
"""

from __future__ import annotations

import os
import sys
import time

from city.adapters import common
from city.adapters.common import AdapterError, progress


def adapters() -> dict:
    from city.adapters import aider

    return {"aider": aider.run}


def main() -> int:
    os.umask(0o007)   # group 0 inside, the city user's group on the host
    os.makedirs(os.environ.get("HOME", "/tmp/home"), exist_ok=True)
    name = os.environ.get("CITY_ADAPTER", "")
    worker = os.environ.get("CITY_WORKER", "")
    started = time.monotonic()
    report: dict = {"adapter": name, "worker": worker, "tests": "not run", "confidence": "unknown",
                    "questions": []}
    try:
        job = common.load_job()
    except AdapterError as exc:
        common.fail(str(exc))
        return 1
    report["job_id"] = job["id"]
    if name == "claude" and os.environ.get("ANTHROPIC_API_KEY"):
        # Never bill the API: the Claude worker uses the Pro subscription only.
        report.update(outcome="error", error="ANTHROPIC_API_KEY is set: the claude adapter refuses to run")
        common.write_report(report)
        return 0
    run = adapters().get(name)
    code, lines = 1, []
    try:
        if run is None:
            raise AdapterError(f"unknown adapter {name!r}")
        progress(f"job {job['id']} attempt {job.get('attempt')}: {job['title']} ({name}, {worker})")
        common.ensure_branch(job["branch"])
        minutes = int(os.environ.get("CITY_JOB_MINUTES", "60"))
        code, lines, extra = run(job, timeout=max(60, minutes * 60 - 90))
        report.update(extra)
        common.commit_leftovers(job["id"])
        report.update(common.diff_summary(job.get("base_commit")))
        changed = bool(report.get("commits")) or bool(report.get("files"))
        if code == 124:
            report["outcome"] = "timeout"
        elif code != 0:
            report["outcome"] = "error"
            report["error"] = f"{name} exited with code {code}"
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
    report["summary"] = common.summary_from(lines)
    try:
        common.write_report(report)
    except OSError as exc:
        common.fail(f"cannot write the report: {exc}")
        return 1
    progress(f"report written: {report['outcome']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
