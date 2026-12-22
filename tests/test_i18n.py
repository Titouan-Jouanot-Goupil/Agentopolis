"""The website's languages (city/web/i18n.py, city/web/locales/*.json)."""

import ast
import re
from pathlib import Path

import jinja2
import pytest
from jinja2.ext import extract_from_ast

from city.web import i18n

from .test_web import add_admin, login

CITY = Path(__file__).resolve().parent.parent / "city"
TRANSLATIONS = sorted(set(i18n.LANGUAGES) - {i18n.DEFAULT})


def used_strings() -> set[str]:
    """Every text marked in the templates and in Python, and the tables shown through _()."""
    from city.audits import AREA_LABELS
    from city.config import SETTING_HELP
    from city.tester.drills import EXPECTED
    from city.tester.service import TITLES
    from city.web.help import HELP
    from city.web.citymap import SERVICES
    from city.web.routes.security import RESULTS, TASKS, TEST_RESULTS
    from city.web.routes.status import VOLUMES
    from city.web.routes.workers import RECOMMENDATION_LABELS
    from city.workers.files import ADAPTER_SPECS

    env = jinja2.Environment()
    i18n.install(env)
    out = {*i18n.SCRIPT_TEXTS, *AREA_LABELS.values(), *SETTING_HELP.values(), *EXPECTED.values(), *TITLES.values(),
           *SERVICES.values(), *RESULTS.values(), *TASKS.values(), *TEST_RESULTS.values(),
           *(a.about for a in ADAPTER_SPECS.values()), *(t for pair in VOLUMES.values() for t in pair),
           *(t for pair in HELP.values() for t in pair), *(t for t in RECOMMENDATION_LABELS.values() if t)}
    for f in (CITY / "web/templates").rglob("*.html"):
        for _, function, message in extract_from_ast(env.parse(f.read_text(encoding="utf-8"))):
            if function in ("_", "gettext", "ngettext"):
                out |= {m for m in (message if isinstance(message, tuple) else (message,)) if isinstance(m, str)}
    for f in CITY.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr" and node.args \
                    and isinstance(node.args[0], ast.Constant):
                out.add(node.args[0].value)
    return out


def fields(text: str) -> list[str]:
    """Its values, "%(n)s" in templates and "{n}" in Python, and its HTML tags."""
    return sorted(set(re.findall(r"%\(\w+\)s|\{\w+(?::[^}]*)?\}|</?\w+>", text)))


def test_french_has_every_marked_text():
    assert sorted(used_strings() - set(i18n.LANGUAGES["fr"]["strings"])) == []


def test_no_fixed_text_is_left_unmarked():
    """A new page with plain English in it would stay English in every language."""
    marked = re.compile(r"\{% trans.*?\{% endtrans %\}|\{#.*?#\}|\{\{.*?\}\}|\{%.*?%\}|<(script|style|svg|code|pre)\b.*?</\1>"
                        r"|<title>.*?</title>", re.S)
    names = re.compile(r"Agentopolis( demo)?|README|UTC|EUR|CPU|ago|MCP|&\w+;")
    left = {}
    for f in (CITY / "web/templates").rglob("*.html"):
        text = marked.sub(" ", f.read_text(encoding="utf-8"))
        words = re.findall(r"[A-Za-z]{3,}", names.sub(" ", re.sub(r"<[^>]*>", " ", text)))
        if words:
            left[f.name] = words
    assert left == {}


def test_blocks_count_escape_and_translate():
    env = jinja2.Environment(autoescape=True)
    i18n.install(env)
    page = env.from_string("{% trans n=n %}{{ n }} <b>line</b>{% pluralize %}{{ n }} <b>lines</b>{% endtrans %} {{ _(w) }}")
    assert page.render(n=1, w="Send") == "1 <b>line</b> Send" and page.render(n=0, w="<i>") == "0 <b>lines</b> &lt;i&gt;"
    quoted = env.from_string("{% trans name=name %}Type {{ name }} to confirm{% endtrans %}")
    token = i18n._current.set("fr")
    try:
        assert quoted.render(name="<x>") == "Tapez &lt;x&gt; pour confirmer"
        assert i18n._ngettext("%(n)s problem", "%(n)s problems", 0) == "%(n)s problème"
    finally:
        i18n._current.reset(token)


@pytest.mark.parametrize("code", TRANSLATIONS)
def test_a_translation_keeps_the_placeholders(code):
    language = i18n.LANGUAGES[code]
    assert language["name"]
    for source, text in language["strings"].items():
        assert text.strip() and fields(text) == fields(source), source


def test_the_button_switches_and_comes_back(client):
    page = client.get("/city/")
    assert '<html lang="en">' in page.text and "/city/language/fr?next=" in page.text
    r = client.get("/city/language/fr?next=/city/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/city/"
    page = client.get("/city/")
    assert '<html lang="fr">' in page.text and "Mot de passe" in page.text and ">English</a>" in page.text
    client.get("/city/language/en?next=/city/")
    assert "Password" in client.get("/city/").text


def test_signed_in_menu_in_french(client, store):
    add_admin(store)
    assert login(client).status_code == 303
    client.get("/city/language/fr")
    assert "Déconnexion" in client.get("/city/").text


@pytest.mark.parametrize("target", ["https://example.com/", "//example.com", "/city//example.com", "/other", ""])
def test_never_redirects_outside_the_city(client, target):
    r = client.get("/city/language/fr", params={"next": target}, follow_redirects=False)
    assert r.headers["location"] == "/city/"


def test_unknown_language(client):
    assert client.get("/city/language/xx", follow_redirects=False).status_code == 404


def test_a_new_file_is_a_new_language_and_missing_texts_stay_english(tmp_path, monkeypatch):
    (tmp_path / "es.json").write_text('{"name": "Español", "strings": {"Send": "Enviar"}}', encoding="utf-8")
    monkeypatch.setattr(i18n, "LANGUAGES", i18n.load(tmp_path))
    token = i18n._current.set("es")
    try:
        assert i18n.tr("Send") == "Enviar" and i18n.tr("{n} min ago", n=3) == "3 min ago"
        assert i18n.others() == [("en", "English")]
    finally:
        i18n._current.reset(token)


def test_every_css_color_variable_exists():
    """A missing one falls back to a light colour: chat messages were unreadable in dark mode."""
    css = (CITY / "web/static/city.css").read_text(encoding="utf-8")
    assert set(re.findall(r"var\((--[\w-]+)", css)) - set(re.findall(r"(--[\w-]+)\s*:", css)) == set()
