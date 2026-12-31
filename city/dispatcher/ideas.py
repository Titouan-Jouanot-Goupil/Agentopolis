"""Pure scheduling and prompt construction for daily project ideas."""

from __future__ import annotations

from datetime import UTC, datetime, time


def idea_due(project: dict, now: datetime, created_today: int) -> bool:
    """Whether an enabled project's daily ideas are due at this UTC instant."""
    if not project.get("ideas_enabled") or created_today >= project.get("ideas_per_day", 1):
        return False
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_utc = now.astimezone(UTC)
    try:
        hour, minute = (int(part) for part in str(project.get("ideas_time", "09:00")).split(":"))
        scheduled = time(hour, minute)
    except (TypeError, ValueError):
        return False
    return now_utc.timetz().replace(tzinfo=None) >= scheduled


# The website's "Turn into a job" reads these labels (city/web/routes/jobs.py idea_conversion_fields).
REPORT_FORMAT = (
    "Write your report EXACTLY in this format, with these five labels at the start of their lines, "
    "no Markdown headings, nothing before the first label:\n"
    "Title: <one line, imperative, e.g. Add a French version of the home page>\n"
    "Why it helps: <2 to 4 sentences>\n"
    "Files involved: <one path per line>\n"
    "Done criteria: <a checkable list, one item per line>\n"
    "Size: <S, M or L>"
)


def idea_job(project: dict, now: datetime, previous_ideas: list[str], open_jobs: list[str],
             topic: str | None = None) -> dict:
    """Build the report-only job fields, without database or clock access."""
    day = now.astimezone(UTC).date().isoformat()
    focus = str(project.get("ideas_focus") or "both")
    titles = [*previous_ideas, *open_jobs]
    context = "Do not repeat these:\n" + ("\n".join(f"- {title}" for title in titles) if titles else "- (none)")
    if topic is None:
        title = f"Idea: {day}"
        goal = (
            f"Propose ONE small, concrete improvement (focus: {focus}) for this project. "
            "The repository is the current working directory; start by reading README.md there and then the main "
            "source files. Do not change any file and make no commit. " + REPORT_FORMAT
        )
    else:
        title = f"Idea: {day}: {topic[:60]}"
        goal = (
            f"Propose ONE concrete idea on this topic: {topic}. "
            "The topic decides how big it is: a bold topic wants a bold idea, described precisely enough to build. "
            "The repository is the current working directory; start by reading README.md there and then the main "
            "source files. Do not change any file and make no commit. " + REPORT_FORMAT
        )
    return {
        "title": title,
        "goal": goal,
        "context": context,
        "done_criteria": "The report is exactly the five labelled lines of the format in the goal, for ONE idea.",
        "capability": "research",          # the 3B local model answered without reading the repo
        "kind": "idea",
        "depends_on": [],
    }
