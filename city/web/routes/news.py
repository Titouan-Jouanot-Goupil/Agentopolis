"""The "What's new" page: one entry per version of the city, newest first. Opening it
clears the dot in the menu, for this browser."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city import news
from city.web.pages import render, signed_in

router = APIRouter()
SEEN_COOKIE = "city_news"


@router.get("/news", response_class=HTMLResponse)
async def news_page(request: Request) -> Response:
    session = await signed_in(request)          # members read it too: the subjects only
    settings = request.app.state.settings
    entries = news.news()
    if getattr(session, "role", "admin") == "member":
        entries = news.for_members(entries)
    resp = render(request, "news.html", session, entries=entries, news_seen=True)
    resp.set_cookie(SEEN_COOKIE, news.latest(), max_age=365 * 86400, path=settings.base_path,
                    secure=request.url.scheme == "https", httponly=True, samesite="lax")
    return resp
