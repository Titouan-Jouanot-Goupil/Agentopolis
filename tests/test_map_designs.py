"""Live City map designs are plug-in folders: every one is complete, scoped to itself,
and shown in the selector."""

import re
from pathlib import Path

from city.web.map_designs import DESIGNS_DIR, discover

ROOT = Path(__file__).resolve().parents[1]


def test_every_design_folder_is_complete_and_discovered():
    folders = [p for p in DESIGNS_DIR.iterdir() if p.is_dir() and not p.name.startswith("_")]
    found = {d["slug"] for d in discover()}
    for folder in folders:
        assert (folder / "design.json").is_file() and (folder / "design.css").is_file(), folder
        assert folder.name in found, folder
    assert {"classic", "night", "blueprint", "clear", "compact"} <= found
    assert discover()[0]["slug"] == "classic"
    assert (DESIGNS_DIR / "_template" / "design.css").is_file() and "_template" not in found


def test_design_rules_are_scoped_to_their_design():
    for folder in DESIGNS_DIR.iterdir():
        if not folder.is_dir() or folder.name.startswith("_"):
            continue
        css = re.sub(r"/\*.*?\*/", "", (folder / "design.css").read_text(), flags=re.S)
        # Keyframes have no selector: their name is what keeps them apart.
        names = re.findall(r"@keyframes ([\w-]+)", css)
        assert all(n.startswith(folder.name + "-") for n in names), (folder.name, names)
        css = re.sub(r"@keyframes [\w-]+ \{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
        css = re.sub(r"@media [^{]*\{", "", css)       # the rules inside a media query stay scoped
        for selector_group in re.findall(r"([^{}]+)\{", css):
            for selector in selector_group.split(","):
                assert f'.city-scene[data-design="{folder.name}"]' in selector, (folder.name, selector.strip())


def test_selector_and_script_use_the_designs():
    live = (ROOT / "city/web/templates/partials/city_live.html").read_text()
    assert "<select" not in live                  # the refresh every 2 seconds would close an open list
    assert "data-map-design" in live and 'data-design="classic"' in live
    js = (ROOT / "city/web/static/city-map.js").read_text()
    assert "city-map-design" in js and "scene.dataset.design" in js and "htmx:afterSwap" in js


def test_clear_design_is_discovered_with_name_and_description():
    clear = next(d for d in discover() if d["slug"] == "clear")
    assert clear["name"] and clear["description"]


def test_compact_design_is_described_and_needs_no_breakpoint():
    compact = next(d for d in discover() if d["slug"] == "compact")
    assert compact["name"] == "Compact" and compact["description"]
    css = (DESIGNS_DIR / "compact" / "design.css").read_text()
    assert "@media" not in css and "@keyframes" not in css and "url(" not in css
