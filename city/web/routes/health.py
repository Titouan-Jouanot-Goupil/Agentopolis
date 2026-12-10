"""Public health probes for Docker and outside monitors."""

from datetime import datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    try:
        await request.app.state.store.ping()
    except Exception as exc:  # noqa: BLE001 - any failure means "db down"
        return JSONResponse({"status": "degraded", "db": "down", "error": type(exc).__name__}, status_code=503)
    return JSONResponse({"status": "ok", "db": "ok"}, headers={"cache-control": "no-store"})


@router.get("/health/city")
async def city_health(request: Request) -> JSONResponse:
    db_status = "ok"
    try:
        await request.app.state.store.ping()
    except Exception:  # noqa: BLE001 - any failure means "db down"
        db_status = "down"

    records = request.app.state.records
    try:
        snapshot = await records.live_get()
        jobs = await records.job_counts()
    except Exception:  # noqa: BLE001 - records live in the db: report it, never a 500
        db_status, snapshot, jobs = "down", None, {}
    age = None
    dispatcher = "missing"
    if snapshot:
        age = snapshot.get("age_s")
        if age is None and snapshot.get("saved_at"):
            saved_at = snapshot["saved_at"]
            age = (datetime.now(saved_at.tzinfo) - saved_at).total_seconds()
        if age is not None:
            age = max(0.0, round(float(age), 1))
            dispatcher = "ok" if age < 30 else "stale"

    services = [
        {"name": str(name), "state": str(service.get("state") or "unknown"),
         "health": str(service.get("health") or "none")}
        for name, service in (snapshot or {}).get("services", {}).items()
    ]
    services_ok = all(s["state"] == "running" and s["health"] not in ("unhealthy", "starting")
                      for s in services)
    body = {
        "status": "ok" if db_status == "ok" and dispatcher == "ok" and services_ok else "degraded",
        "db": db_status,
        "dispatcher": {"status": dispatcher, "age_s": age},
        "services": services,
        "jobs": jobs,
    }
    status_code = 200 if body["status"] == "ok" else 503
    return JSONResponse(body, status_code=status_code, headers={"cache-control": "no-store"})
