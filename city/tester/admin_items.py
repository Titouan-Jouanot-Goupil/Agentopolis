"""Which For admins items are already done: their GitHub issues and pull requests are closed.

The planner writes items under "## For the admin" (copied to city_state admin_notes by the
dispatcher). An item that names GitHub issues or pull requests (a github.com URL, or
"issue #N" / "PR #N" / "pull request #N" for settings.issues_repo) is done once all of them
are closed or merged. The tester (it has internet) asks GitHub's public API at most once an
hour, or when the notes change, and keeps the answer in city_state admin_items; the website
hides done items until the planner removes them.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta

import httpx

STATE_KEY = "admin_items"
EVERY = timedelta(hours=1)
URL_RE = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/(issues|pull)/(\d+)")
SHORT_RE = re.compile(r"\b(?:issue|PR|pull request)\s+#(\d+)", re.IGNORECASE)


def refs(text: str, issues_repo: str = "") -> list[str]:
    """GitHub references in a piece of text, as "owner/repo#N"."""
    found = [f"{o}/{r}#{n}" for o, r, _, n in URL_RE.findall(text)]
    if issues_repo:
        found += [f"{issues_repo}#{n}" for n in SHORT_RE.findall(text)]
    return sorted(set(found))


def due(now: datetime, section: str, state: dict | None) -> bool:
    state = state or {}
    digest = hashlib.sha256(section.encode()).hexdigest()
    try:
        checked = datetime.fromisoformat(str(state.get("checked_at")))
    except ValueError:
        return True
    return state.get("digest") != digest or now - checked >= EVERY


async def closed(ref: str, client: httpx.AsyncClient) -> bool | None:
    """True when closed or merged, False when open, None when GitHub did not say."""
    repo, number = ref.split("#")
    try:
        r = await client.get(f"https://api.github.com/repos/{repo}/issues/{number}",
                             headers={"Accept": "application/vnd.github+json", "User-Agent": "agentopolis-tester"})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    return r.json().get("state") == "closed"


async def check(records, settings, now: datetime | None = None, client: httpx.AsyncClient | None = None) -> dict | None:
    """Refresh the done references when due; returns the new state or None."""
    now = now or datetime.now(UTC)
    notes = await records.state_get("admin_notes") or {}
    section = str(notes.get("section") or "")
    state = await records.state_get(STATE_KEY)
    if not due(now, section, state):
        return None
    all_refs = refs(section, getattr(settings, "issues_repo", "") or "")
    done: list[str] = []
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        for ref in all_refs[:30]:                # 60 unauthenticated calls an hour: stay well below
            if await closed(ref, client):
                done.append(ref)
    finally:
        if own:
            await client.aclose()
    result = {"checked_at": now.isoformat(), "digest": hashlib.sha256(section.encode()).hexdigest(),
              "refs": all_refs, "done": done}
    await records.state_set(STATE_KEY, result)
    return result
