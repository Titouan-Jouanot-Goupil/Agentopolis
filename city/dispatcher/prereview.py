"""Worker pre-review: a free worker checks each work job in review before the planner does.

For each work job that reaches review (its build check over), the dispatcher files a
report-only review job (kind "review", capability research) in the same project, with the
job's goal, done criteria, report, build result and diff in its context. When the review
job ends, its verdict goes on the reviewed job (jobs.pre_review, and "pre_review" in its
report, which the planner reads with get_report) and the review job is closed. The
automatic planner review waits for the verdict, at most 6 hours (records.jobs_awaiting_review).
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

DIFF_MAX = 30_000
VERDICT_RE = re.compile(r"^\s*(?:\*\*)?verdict(?:\*\*)?\s*:\s*(?:\*\*)?\s*(pass|fail)\b", re.IGNORECASE | re.MULTILINE)
FORMAT = ("Write your report EXACTLY in this format:\n"
          "Verdict: PASS or FAIL\n"
          "Criteria: one line per done criterion: met / not met, and why\n"
          "Tests: the pass/fail counts the worker reported, or \"none reported\"\n"
          "Problems: concrete problems with file and line, or \"none\"")


def review_job(job: dict, diff: dict | None) -> dict:
    """The fields of the review job for one work job in review."""
    report = job.get("report") or {}
    text = report.get("summary") or report.get("report") or json.dumps(report, default=str)[:6000]
    text = f"{text}\n\nTests (as reported): {report.get('tests', 'not given')}; commits: {report.get('commits', '?')}"
    body = ((diff or {}).get("diff") or "")
    files = re.findall(r"^diff --git a/(\S+) ", body, re.MULTILINE)
    stat = "\n".join(files) or "(no diff recorded)"
    if len(body) > DIFF_MAX:
        body = body[:DIFF_MAX] + f"\n... (diff cut at {DIFF_MAX} characters)"
    build = job.get("build_status") or "no build check"
    if job.get("build_error"):
        build += f": {str(job['build_error'])[:1500]}"
    context = (f"Job #{job['id']} ({job.get('project_name')}), by {job.get('worker_name') or 'a worker'}.\n\n"
               f"## Its goal\n{job.get('goal') or ''}\n\n## Its done criteria\n{job.get('done_criteria') or ''}\n\n"
               f"## Its context\n{(job.get('context') or '')[:4000]}\n\n## The worker's report\n{str(text)[:6000]}\n\n"
               f"## The city's build check\n{build}\n\n## Files changed\n{stat}\n\n## Diff\n{body}")
    return {
        "title": f"Review #{job['id']}: {job.get('title') or ''}"[:200],
        "goal": ("Check whether job #" + str(job["id"]) + " meets its done criteria, from its diff, its report and "
                 "the build check in the context (the repository in the working directory is the project's main "
                 "branch, WITHOUT this job's change: read it for surrounding code only). Do not change any file and "
                 "make no commit. FAIL when a criterion is not met, tests were required but no pass/fail count is "
                 "reported, the build check failed because of this change, or the diff does something the goal did "
                 "not ask for. " + FORMAT),
        "context": context,
        "done_criteria": "The report starts with 'Verdict: PASS' or 'Verdict: FAIL', then the criteria, tests and problems.",
    }


def verdict(review: dict) -> dict:
    """The pre-review to keep on the reviewed job, from the finished review job."""
    report = review.get("report") or {}
    text = str(report.get("summary") or report.get("report") or "")
    found = VERDICT_RE.search(text)
    if review.get("status") != "in_review" or not found:
        return {"status": "none", "review_job": review["id"], "worker": review.get("worker_slug"),
                "note": "the review job ended without a verdict", "at": datetime.now(UTC).isoformat()}
    return {"status": "done", "verdict": found.group(1).upper(), "review_job": review["id"],
            "worker": review.get("worker_slug"), "text": text[:4000], "at": datetime.now(UTC).isoformat()}


def reviewed_id(review: dict) -> int | None:
    match = re.match(r"Review #(\d+):", review.get("title") or "")
    return int(match.group(1)) if match else None


async def step(records, log) -> None:
    """File review jobs for new work jobs in review; collect finished review jobs."""
    for job in await records.jobs_needing_pre_review():
        fields = review_job(job, await records.job_diff_get(job["id"]))
        rid = await records.job_create(job["project_id"], fields["title"], fields["goal"], fields["context"],
                                       fields["done_criteria"], capability="research", priority=30, kind="review")
        await records.job_pre_review_set(job["id"], {"status": "pending", "review_job": rid,
                                                     "filed": datetime.now(UTC).isoformat()})
        log.info("pre-review: job %s filed for job %s", rid, job["id"])
    for rid in await records.pre_reviews_orphaned():
        await records.job_cancel(rid)
        log.info("pre-review: job %s cancelled: the job it checks left review", rid)
    for review in await records.pre_reviews_done():
        result = verdict(review)
        target = reviewed_id(review)
        job = await records.job_get(target) if target else None
        # A job tried again since is another piece of work: an old verdict must not judge it.
        if job and (job.get("pre_review") or {}).get("review_job") == review["id"]:
            await records.job_pre_review_set(target, result, in_report=True)
        await records.job_pre_review_set(review["id"], {"status": "collected", "for": target})
        if review.get("status") == "in_review":
            await records.job_accept(review["id"], "pre-review")
        log.info("pre-review: job %s for job %s: %s", review["id"], target, result.get("verdict") or result["status"])
