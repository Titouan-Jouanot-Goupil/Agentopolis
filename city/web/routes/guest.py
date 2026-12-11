"""Public, read-only demo pages. These handlers use no live city services."""

import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from city.web.demo import DEMO_JOBS, DEMO_PROJECT, DEMO_WORKERS, demo_city
from city.web.help import HELP

router = APIRouter()
REPO_README = Path(__file__).resolve().parents[3] / "README.md"


def render(request: Request, template: str, **context) -> HTMLResponse:
    response = request.app.state.templates.TemplateResponse(
        request, template, context
    )
    response.headers["cache-control"] = "no-store"
    return response


@router.get("/guest", response_class=HTMLResponse)
async def guest(request: Request) -> HTMLResponse:
    return render(request, "guest.html", v=demo_city(), project=DEMO_PROJECT, jobs=DEMO_JOBS,
                  workers=DEMO_WORKERS)


@router.get("/guest/readme", response_class=HTMLResponse)
async def guest_readme(request: Request) -> HTMLResponse:
    # This is the sole filesystem read permitted in guest handlers.
    configured = Path(os.environ.get("CITY_README", "/app/README.md"))
    readme = configured if configured.is_file() else REPO_README
    try:
        body = readme.read_text(encoding="utf-8") if readme.is_file() else ""
    except OSError:
        body = ""
    return render(request, "guest_readme.html", readme=body)


@router.get("/guest/help", response_class=HTMLResponse)
async def guest_help(request: Request) -> HTMLResponse:
    return render(request, "guest_help.html", help_entries=HELP.values())
