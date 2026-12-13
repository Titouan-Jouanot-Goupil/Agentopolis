"""Admin-only problems shared by the Security and City pages."""

from __future__ import annotations

import re


LOGIN_RE = re.compile(r"not signed in|login|sign(ed)? out|expired|oauth|authentication", re.I)
LIMIT_RE = re.compile(r"claude|login|oauth|authentication|pro limit|quota|rate limit|limit", re.I)
NOTIFIED_KEY = "needs_you_notified"


def _text(value) -> str:
    return str(value or "").strip()


async def needs_you(records) -> list[dict]:
    items: list[dict] = []
    workers = await records.workers_list(include_removed=False)
    ready = await records.job_list(status="ready", limit=1000)
    ready += await records.job_list(status="retry", limit=1000)

    for worker in workers:
        blob = " ".join(_text(v) for v in (
            worker.get("last_error"), worker.get("test_error"), worker.get("login_status"),
            (worker.get("test_result") or {}).get("error") if isinstance(worker.get("test_result"), dict) else "",
        ))
        if LOGIN_RE.search(blob):
            items.append({
                "key": f"worker-login:{worker['slug']}",
                "text": f"Log in to {worker['name']} again on the Workers page, then test its login.",
            })

    enabled = [w for w in workers
               if (w.get("config") or {}).get("enabled", True)
               and w["status"] not in ("removed", "locked", "disabled")]
    if ready and enabled and all(w["status"] in ("sleeping", "error") for w in enabled):
        until = []
        for worker in enabled:
            for field in ("resets_at", "available_at"):
                value = worker.get(field)
                if value:
                    until.append(str(value))
                    break
        when = " " + "until " + min(until) if until else ""
        items.append({
            "key": "all-workers-unavailable",
            "text": f"Fix the worker logins or errors; ready jobs are waiting{when}.",
        })

    reviews = await records.reviews_recent(3) if hasattr(records, "reviews_recent") else []
    if len(reviews) >= 3:
        first_three = reviews[:3]
        if all(r["status"] in ("failed", "limit") for r in first_three):
            blob = " ".join(_text(r.get("error")) for r in first_three)
            if LIMIT_RE.search(blob):
                items.append({
                    "key": "planner-reviews-failed",
                    "text": "Sign in to Claude on the Planner page or wait for the Pro limit to reset.",
                })

    patch_runs = await records.patch_runs(2) if hasattr(records, "patch_runs") else []
    if len(patch_runs) >= 2 and all(r["result"] == "failed" for r in patch_runs[:2]):
        items.append({
            "key": "patch-failed-twice",
            "text": "Open the failed patch run on the Security page, fix it, and retry Patch now.",
        })

    await notify_needs_you(records, items)
    return items


async def notify_needs_you(records, items: list[dict]) -> None:
    """One hook for Web Push notifications; call once per new item when #147 exists."""
    notified = ((await records.state_get(NOTIFIED_KEY)) or {}).get("keys") or []
    notified_set = set(notified)
    new = [item for item in items if item["key"] not in notified_set]
    if not new:
        return
    # TODO(#147): when Web Push is merged, send each item's text once and mark it reported.
    await records.state_set(NOTIFIED_KEY, {"keys": sorted(notified_set | {item["key"] for item in new})})
