"""The "?" help next to page and section titles (issue #17): a popover, no script."""

import re
from pathlib import Path

import jinja2
import pytest

from city.web import i18n
from city.web.help import HELP

from .conftest import needs_pg
from .test_phase4_pg import admin_session, city, ready_project  # noqa: F401  (fixture)

TEMPLATES = Path(__file__).resolve().parent.parent / "city" / "web" / "templates"
USE = re.compile(r"""\{\{\s*help\(\s*["']([\w-]+)["']\s*\)\s*\}\}""")


def used_keys() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for f in TEMPLATES.rglob("*.html"):
        if f.name == "help.html":       # the macro itself; its comment shows an example call
            continue
        for key in USE.findall(f.read_text()):
            found.setdefault(key, []).append(f.name)
    return found


def test_every_help_in_a_template_has_a_text_and_every_text_is_used():
    used = used_keys()
    assert set(used) - set(HELP) == set(), "help() keys with no text in city/web/help.py"
    assert set(HELP) - set(used) == set(), "texts in city/web/help.py that no template shows"
    for key, (title, text) in HELP.items():
        assert title and 60 <= len(text) <= 600, key


def test_templates_that_call_help_import_it():
    for f in TEMPLATES.rglob("*.html"):
        t = f.read_text()
        if f.name != "help.html" and USE.search(t):
            assert '{% from "partials/help.html" import help %}' in t, f.name


def render(key, texts=HELP):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True)
    i18n.install(env)
    env.globals["help_text"] = texts.__getitem__
    return env.from_string('{% from "partials/help.html" import help %}<h1>T {{ help(k) }}</h1>').render(k=key)


def test_the_help_is_a_popover_with_no_script_and_escaped_text():
    html = render("jobs")
    assert '<button type="button" class="help" id="help-btn-jobs" popovertarget="help-jobs" aria-label="Help: Jobs"' in html
    assert '<span id="help-jobs" class="help-pop" popover role="note" aria-label="Jobs">' in html
    assert 'popovertarget="help-jobs" popovertargetaction="hide" aria-label="Close"' in html     # the x
    assert "<script" not in html and "<div" not in html and "<p" not in html   # valid inside a heading
    html = render("x", {"x": ("A <b>", 'say "hi" & <i>bye</i>')})
    assert "<b>" not in html and "<i>" not in html and "&lt;i&gt;" in html


def test_every_help_has_its_anchor_in_the_stylesheet():
    css = (TEMPLATES.parent / "static" / "city.css").read_text()
    for key in HELP:      # an inline style would break the CSP, so each anchor name is in city.css
        assert f"#help-btn-{key} {{ anchor-name: --help-{key}; }} #help-{key} {{ position-anchor: --help-{key}; }}" in css, key


def test_help_buttons_stay_circular_and_have_a_phone_hit_area():
    css = (TEMPLATES.parent / "static" / "city.css").read_text()
    rule = re.search(r"body\.app button\.help\s*\{([^}]*)\}", css)
    assert rule is not None
    assert re.search(r"aspect-ratio:\s*1(?:\s*/\s*1)?", rule.group(1))
    assert re.search(r"border-radius:\s*50%", rule.group(1))
    assert re.search(r"flex-shrink:\s*0", rule.group(1))
    assert re.search(r"line-height:\s*1(?:\s|;)", rule.group(1))
    assert "padding: 0" in rule.group(1)
    assert "body.app button.help::before" in css and "inset: -.45rem" in css


def test_an_unknown_key_fails_loudly():
    with pytest.raises(KeyError):
        render("no-such-help")


@needs_pg
def test_the_pages_show_their_help(city):
    admin_session(city)
    pid = ready_project(city)
    jid = city.call(city.records.job_create, pid, "A job", "Do it")   # the task graph shows once there is a job
    for path, keys in [("/city/", ["city"]), (f"/city/jobs/{jid}", ["job"]), ("/city/projects", ["projects"]), ("/city/jobs", ["jobs"]),
                       (f"/city/projects/{pid}", ["project", "task-graph", "preview-settings"]),
                       ("/city/workers", ["workers"]), ("/city/planner", ["planner", "auto-reviews"]),
                       ("/city/security", ["security"]), ("/city/status", ["status"]),
                       ("/city/settings", ["settings", "paid", "git-credentials"])]:
        r = city.get(path)
        assert r.status_code == 200, path
        for key in keys:
            assert f'popovertarget="help-{key}"' in r.text and f'id="help-{key}"' in r.text, (path, key)
