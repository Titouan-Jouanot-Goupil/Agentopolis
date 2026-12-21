"""The language buttons: remember the choice in a cookie and go back to the page."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from city.web import i18n
from city.web.pages import local_next

router = APIRouter()


@router.get("/language/{code}")
async def choose_language(request: Request, code: str) -> Response:
    if code not in i18n.LANGUAGES:
        return Response("Unknown language", status_code=404)
    settings = request.app.state.settings
    path = local_next(request, request.query_params.get("next")) or "/"
    resp = RedirectResponse(settings.base_path + path, status_code=303)
    resp.set_cookie(i18n.COOKIE_NAME, code, max_age=365 * 86400, path=settings.base_path,
                    httponly=True, samesite="lax", secure=request.url.scheme == "https")
    resp.headers["cache-control"] = "no-store"
    return resp
