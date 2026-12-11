"""Fixed, fictional data used by the public guest map. No live state is read."""

from datetime import UTC, datetime, timedelta

from city.web.citymap import city_view

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
DEMO_PROJECT = {"name": "demo-shop"}
DEMO_JOBS = [{"id": 1, "title": "Add demo product search"},
             {"id": 2, "title": "Improve sample product cards"}]
DEMO_WORKERS = [
    {"slug": "fox-1", "name": "fox-1", "status": "working", "cost_class": "free",
     "running": 1, "max_running": 2, "capabilities": [], "status_since": NOW - timedelta(minutes=8)},
    {"slug": "turtle-1", "name": "turtle-1", "status": "idle", "cost_class": "included",
     "running": 0, "max_running": 1, "capabilities": [], "status_since": NOW - timedelta(minutes=3)},
]


def demo_city() -> dict:
    live = {"age_s": 1, "known": ["web", "dispatcher", "planner"],
            "services": {name: {"state": "running", "health": "healthy"}
                         for name in ("web", "dispatcher", "planner")},
            "jobs": {"1": {"worker": "fox-1", "rx_bps": 128, "tx_bps": 64, "moved_at": 1}},
            "dispatcher": {}, "errors": []}
    titles = {1: (DEMO_JOBS[0]["title"], "Building the sample search page")}
    return city_view(live, DEMO_WORKERS, titles, nowdt=NOW, ready_jobs=len(DEMO_JOBS))
