"""Public, read-only demo pages. These handlers use no live city services."""

from pathlib import Path
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
import markdown

from city.web.demo import DEMO_JOBS, DEMO_PROJECT, DEMO_WORKERS, demo_city

router = APIRouter()
README = Path(__file__).resolve().parents[3] / "README.md"


def render(request: Request, template: str, **context) -> HTMLResponse:
    response = request.app.state.templates.TemplateResponse(
        request, template, context
    )
    response.headers["cache-control"] = "public, max-age=300"
    return response


@router.get("/guest", response_class=HTMLResponse)
async def guest(request: Request) -> HTMLResponse:
    return render(request, "guest.html", v=demo_city(), project=DEMO_PROJECT, jobs=DEMO_JOBS,
                  workers=DEMO_WORKERS)


@router.get("/guest/readme", response_class=HTMLResponse)
async def guest_readme(request: Request) -> HTMLResponse:
    # This is the sole filesystem read permitted in guest handlers.
    body = markdown.markdown(README.read_text(encoding="utf-8"), extensions=["fenced_code", "tables"])
    # README links can target pages outside the guest area; preserve their labels only.
    body = re.sub(r"<a\b[^>]*>(.*?)</a>", r"\1", body, flags=re.IGNORECASE | re.DOTALL)
    return render(request, "guest_readme.html", readme=body)


@router.get("/guest/help", response_class=HTMLResponse)
async def guest_help(request: Request) -> HTMLResponse:
    return render(request, "guest_help.html")
