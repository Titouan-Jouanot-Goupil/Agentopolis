"""GET {base}/health: used by Docker's health check, the tester and the status reporter."""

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
