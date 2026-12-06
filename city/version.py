"""The city's version: the package version (0.<phase>.<fix>) and the git commit
the image was built from.

The Dockerfile writes the commit to the file named by $CITY_BUILD_INFO at build
time, with "changes": true when the build had uncommitted changes. Outside an
image (tests, a venv) there is no such file and only the package version shows.
Shown to signed-in admins only: anonymous pages never tell the version.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from importlib import metadata


@lru_cache(maxsize=1)
def city_version() -> dict:
    try:
        version = metadata.version("city")
    except metadata.PackageNotFoundError:
        version = "dev"
    info: dict = {"version": version, "commit": None, "date": None, "changes": False}
    path = os.environ.get("CITY_BUILD_INFO")
    if path:
        try:
            data = json.loads(open(path, encoding="utf-8").read())
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            if re.fullmatch(r"[0-9a-f]{7,40}", str(data.get("commit") or "")):
                info["commit"] = data["commit"]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(data.get("date") or "")):
                info["date"] = data["date"]
            info["changes"] = data.get("changes") is True
    return info


def version_text(info: dict | None = None) -> str:
    """'0.5.0 · e76a233 (2026-12-06)', with '+ uncommitted changes' when built from them."""
    info = info or city_version()
    text = str(info.get("version") or "dev")
    if info.get("commit"):
        text += f" · {info['commit']}"
        if info.get("date"):
            text += f" ({info['date']})"
        if info.get("changes"):
            text += " + uncommitted changes"
    return text
