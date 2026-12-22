"""Designs of the live City map, discovered from city/web/static/map-designs/<slug>/.

A design is a folder with design.json ({"name", "description"}) and design.css, whose
rules are scoped to .city-scene[data-design="<slug>"]. Folders starting with "_" (the
template) are skipped. See docs/design/MAP-DESIGNS.md.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

DESIGNS_DIR = Path(__file__).resolve().parent / "static" / "map-designs"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LAYOUTS_DIR = Path(__file__).resolve().parent / "templates" / "partials" / "map_layouts"
DEFAULT = "classic"


def discover(root: Path = DESIGNS_DIR) -> list[dict]:
    designs = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        if folder.name.startswith("_") or not SLUG_RE.match(folder.name):
            continue
        if not (folder / "design.css").is_file():
            continue
        try:
            meta = json.loads((folder / "design.json").read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        # A design may bring its own markup: "layout" names a template of LAYOUTS_DIR.
        layout = str(meta.get("layout") or "")
        if layout and not (SLUG_RE.match(layout) and (LAYOUTS_DIR / f"{layout}.html").is_file()):
            continue
        designs.append({"layout": layout, "slug": folder.name, "name": str(meta.get("name") or folder.name)[:60],
                        "description": str(meta.get("description") or "")[:200]})
    designs.sort(key=lambda d: (d["slug"] != DEFAULT, d["name"].lower()))
    return designs


@lru_cache(maxsize=1)
def designs() -> tuple[dict, ...]:
    """Discovered once per process (a new design is deployed with the app)."""
    return tuple(discover())
