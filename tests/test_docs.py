"""The docs keep up with the code (CONTRIBUTING.md, section 3): a setting, a planner tool or a service the
docs forget, or a broken link between them, fails here."""

import re
from pathlib import Path

import pytest

from city.config import Settings
from city.mcp.server import TOOLS

REPO = Path(__file__).resolve().parent.parent
if not (REPO / "README-LARGE.md").is_file():   # the city-app image holds city/ and tests/ only (patch run tests)
    pytest.skip("checks the repository checkout: the docs are not present", allow_module_level=True)
LARGE = (REPO / "README-LARGE.md").read_text()
DOCS = ["README.md", "README-LARGE.md", "CONTRIBUTING.md", "CLAUDE.md", "PLAN.md", "images/planner/CLAUDE.md",
        *sorted(p.name for p in REPO.glob("FEATURE-*.md"))]


def configuration_table() -> str:
    return LARGE.split("## Configuration", 1)[1].split("\n## ", 1)[0]


def test_every_setting_is_in_the_configuration_table():
    table = configuration_table()
    missing = [k for k in Settings.__dataclass_fields__ if f"`{k}`" not in table]
    assert not missing, f"add these settings to README-LARGE.md, Configuration: {missing}"


def test_the_example_settings_name_only_real_settings():
    example = (REPO / "settings.example.toml").read_text()
    keys = re.findall(r"^#?\s*([a-z_]+)\s*=", example, re.M)
    assert keys
    stale = [k for k in keys if k not in Settings.__dataclass_fields__]
    assert not stale, f"settings.example.toml names settings the city no longer reads: {stale}"


def test_every_planner_tool_is_documented():
    rules = (REPO / "images/planner/CLAUDE.md").read_text()
    for name in (t["name"] for t in TOOLS):
        assert f"`{name}`" in rules, f"{name}: add it to images/planner/CLAUDE.md, City tools"
        assert f"`{name}`" in LARGE, f"{name}: add it to README-LARGE.md, The planner"


def test_every_service_is_in_the_manual():
    compose = (REPO / "compose.yaml").read_text()
    services = re.findall(r"^  ([a-z][a-z0-9-]*):\n", compose.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0],
                          re.M)
    assert "web" in services and "planner" in services
    missing = [s for s in services if f"`{s}`" not in LARGE and f"{s}/" not in LARGE]
    assert not missing, f"README-LARGE.md never mentions these compose services: {missing}"


def test_links_between_the_docs_work():
    broken = []
    for name in DOCS:
        path = REPO / name
        for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", path.read_text()):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if not (path.parent / target).exists():
                broken.append(f"{name} -> {target}")
    assert not broken, broken


def test_contributing_is_where_agents_look():
    assert "CONTRIBUTING.md" in (REPO / "CLAUDE.md").read_text()
    assert "/srv/city/app/CONTRIBUTING.md" in (REPO / "images/planner/CLAUDE.md").read_text()
    assert "CONTRIBUTING.md" in (REPO / "README.md").read_text()
