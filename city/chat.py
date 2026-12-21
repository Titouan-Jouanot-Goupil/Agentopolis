"""Member chat: questions answered by the workers, never a change to the city.

A member (created with `city admin create NAME --member`) only sees the chat page. Each
question becomes a report-only job (kind "chat", capability research) in a small project of
its own, CHAT_PROJECT, so it runs in a worker's usual sandbox with an empty repository and
never in a real project. The dispatcher (step) turns the job's report into the answer
message and closes the job; chat jobs never reach the planner's reviews. Admins can chat too.
"""

from __future__ import annotations

import re

CHAT_PROJECT = "member-chat"
MAX_LEN = 4000
MAX_OPEN = 3                      # questions waiting for an answer, per person
HISTORY = 10                      # earlier messages given to the worker


async def ensure_project(records, settings) -> int:
    """The chat's own project: an empty local repository, started at once."""
    project = await records.project_by_name(CHAT_PROJECT)
    if project:
        if project.get("status") != "active":
            await records.project_set_status(project["id"], "active")
        return project["id"]
    pid = await records.project_create(CHAT_PROJECT, f"{settings.projects_dir}/{CHAT_PROJECT}", None)
    if pid is None:                                   # created meanwhile by another request
        return (await records.project_by_name(CHAT_PROJECT))["id"]
    await records.task_create("init", {"branch": "main"}, pid)
    await records.project_set_status(pid, "active")
    return pid


def job_fields(question: str, history: list[dict]) -> dict:
    earlier = "\n\n".join(f"{'Them' if m['author'] == 'you' else 'Answer'}: {m['body'][:1500]}"
                          for m in history[-HISTORY:])
    title = "Chat: " + re.sub(r"\s+", " ", question).strip()[:80]
    return {
        "title": title,
        "goal": ("Answer this question from a person chatting with the city. Give the answer only, in plain text, "
                 "in the language of the question, short unless they ask for detail. Do not change any file, run "
                 "nothing that changes anything, and make no commit: the working directory is an empty scratch "
                 "repository. If you cannot know the answer, say so.\n\nQuestion:\n" + question),
        "context": ("Earlier messages of this conversation, oldest first:\n\n" + earlier) if earlier else "",
        "done_criteria": "The report's summary is the answer to the question.",
    }


def answer_text(job: dict) -> tuple[str, str]:
    """(author, text) of the message for a finished chat job."""
    report = job.get("report") or {}
    text = str(report.get("summary") or "").strip()
    if job.get("status") == "in_review" and text:
        return "worker", text[:20000]
    why = report.get("error") or job.get("last_error") or job.get("status")
    return "city", f"No answer this time ({str(why)[:300]}). Ask again later."


async def step(records, log) -> None:
    """Turn finished chat jobs into answer messages and close them."""
    for job in await records.chat_jobs_finished():
        author, text = answer_text(job)
        await records.chat_add(job["asker"], author, text, job["id"], job.get("worker_name"))
        if job.get("status") == "in_review":
            await records.job_accept(job["id"], "chat")
        log.info("chat: job %s answered (%s)", job["id"], author)
