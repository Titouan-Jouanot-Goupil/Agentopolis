"""Failures become fix jobs for the workers, without waiting for the planner.

The tester calls consider() after each test run: a test that failed (not just
interrupted) and high or critical findings about broken pages or services each
file one job in the city's own project (settings.city_self_project), with the
error and the end of the log. The security service files one for a nightly patch
run that failed or rolled back. One job per problem: a key is filed again only once
its job is finished and COOLDOWN has passed (city_state "autofix").
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

log = logging.getLogger("city.autofix")
STATE_KEY = "autofix"
COOLDOWN = timedelta(days=7)
FINDING_PREFIXES = ("page:", "pages:stale", "service:", "restart-loop:")
# Failures that are not bugs: a deploy restarted the tester, the admin paused tests, a slow start.
TRANSIENT = ("interrupted by a restart", "tests paused", "throwaway copy did not start healthy")
OPEN = ("ready", "retry", "claimed", "in_review", "waiting_input")
RULES = ("City job rules: do NOT bump the version in pyproject.toml. Run the FULL suite (python -m pytest -q) and "
         "report the pass/fail count; fix any failure your change causes. If the cause is not a bug in the city "
         "(a transient outage, an upstream service), say so in the report and change nothing.")


def transient(text: str) -> bool:
    return any(t in text for t in TRANSIENT)


def candidates(kind: str, result: str, summary: dict, log_text: str, findings: list) -> list[dict]:
    """The problems of one test run worth a fix job: [{key, title, goal, context}]."""
    out = []
    error = str((summary or {}).get("error") or "")
    if result == "failed" and not transient(error + "\n" + log_text[-3000:]):
        out.append({"key": f"test:{kind}", "title": f"Fix the failing {kind} test run",
                    "goal": (f"The tester's {kind} run failed{': ' + error if error else ''}. Find the cause in the "
                             "log below and fix the city code or the test, whichever is wrong."),
                    "context": "Last lines of the test run's log:\n\n" + log_text[-5000:]})
    for f in findings:
        if f.severity in ("critical", "high") and f.key.startswith(FINDING_PREFIXES):
            out.append({"key": f"finding:{f.key}", "title": f"Fix: {f.title}"[:200],
                        "goal": f"The tester reported: {f.title}. {f.detail} Find the cause and fix it.",
                        "context": f"Finding {f.key} from the {kind} run. Log tail:\n\n" + log_text[-3000:]})
    return out


async def file(records, settings, problem: dict, now: datetime | None = None) -> int | None:
    """File the fix job unless one for the same key is open or was filed less than COOLDOWN ago."""
    name = getattr(settings, "city_self_project", "") or ""
    if not name:
        return None
    now = now or datetime.now(UTC)
    state = await records.state_get(STATE_KEY) or {}
    entry = state.get(problem["key"]) if isinstance(state.get(problem["key"]), dict) else None
    if entry:
        job = await records.job_get(int(entry.get("job") or 0)) if entry.get("job") else None
        if job and job.get("status") in OPEN:
            return None
        try:
            if now - datetime.fromisoformat(str(entry.get("filed"))) < COOLDOWN:
                return None
        except ValueError:
            pass
    project = await records.project_by_name(name)
    if not project:
        return None
    job_id = await records.job_create(project["id"], problem["title"], problem["goal"],
                                      problem["context"][-6000:] + "\n\n" + RULES,
                                      "1. The cause is found and fixed (or explained as not a city bug).\n"
                                      "2. A test covers it.\n"
                                      "3. Run the FULL suite (python -m pytest -q) and report the pass/fail count.",
                                      capability="code", priority=40)
    state = {k: v for k, v in state.items() if k != "at"}
    state[problem["key"]] = {"job": job_id, "filed": now.isoformat()}
    await records.state_set(STATE_KEY, state)
    log.warning("autofix: job %s filed for %s", job_id, problem["key"])
    return job_id


async def consider(records, settings, kind: str, result: str, summary: dict, log_text: str, findings: list) -> list[int]:
    filed = []
    for problem in candidates(kind, result, summary, log_text, findings):
        try:
            job_id = await file(records, settings, problem)
        except Exception:                        # noqa: BLE001 - never breaks a test run
            log.exception("autofix: could not file a job for %s", problem["key"])
            continue
        if job_id:
            filed.append(job_id)
    return filed
