"""The website's languages (city/web/i18n.py, city/web/locales/*.json)."""

import ast
import re
import string
from pathlib import Path

import pytest

from city.web import i18n

from .test_web import add_admin, login

CITY = Path(__file__).resolve().parent.parent / "city"
CALL = re.compile(r"""(?<![\w.])(?:_|tr)\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""")
TRANSLATIONS = sorted(set(i18n.LANGUAGES) - {i18n.DEFAULT})


def used_strings() -> set[str]:
    files = [f for f in CITY.rglob("*.py") if f.name != "i18n.py"] + list((CITY / "web/templates").rglob("*.html"))
    return {ast.literal_eval(m) for f in files for m in CALL.findall(f.read_text(encoding="utf-8"))}


def fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def test_french_has_every_marked_text():
    assert sorted(used_strings() - set(i18n.LANGUAGES["fr"]["strings"])) == []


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
    assert "Se déconnecter" in client.get("/city/").text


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
