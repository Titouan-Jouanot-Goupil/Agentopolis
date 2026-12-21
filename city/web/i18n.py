"""The website's languages.

English is the source: templates write `_("Send")` and Python writes `tr("Send")`. Each other
language is one file, `city/web/locales/<code>.json`: {"name": "Français", "strings": {"Send":
"Envoyer"}}. Dropping a file there adds the language and its button; a text it lacks stays in
English. Values go in braces: `_("{n} questions waiting", n=3)`.
"""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

COOKIE_NAME = "city_lang"
DEFAULT = "en"
LOCALES = Path(__file__).parent / "locales"

_current: ContextVar[str] = ContextVar("city_lang", default=DEFAULT)


def load(folder: Path = LOCALES) -> dict[str, dict]:
    languages = {DEFAULT: {"name": "English", "strings": {}}}
    for path in sorted(folder.glob("*.json")):
        if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", path.stem):
            languages[path.stem] = json.loads(path.read_text(encoding="utf-8"))
    return languages


LANGUAGES = load()


def current() -> str:
    return _current.get()


def others() -> list[tuple[str, str]]:
    """(code, name) of every language but the current one: the buttons to show."""
    return [(code, lang["name"]) for code, lang in LANGUAGES.items() if code != current()]


def tr(text: str, **values: object) -> str:
    out = LANGUAGES[current()]["strings"].get(text, text)
    return out.format(**values) if values else out


TEMPLATE_GLOBALS = {"_": tr, "language": current, "languages": others}


class Language:
    """ASGI middleware: the language of this request, from its cookie."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        code = DEFAULT
        for key, value in scope.get("headers", []):
            if key == b"cookie":
                try:
                    morsel = SimpleCookie(value.decode("latin-1")).get(COOKIE_NAME)
                except CookieError:
                    morsel = None
                if morsel and morsel.value in LANGUAGES:
                    code = morsel.value
        token = _current.set(code)
        try:
            await self.app(scope, receive, send)
        finally:
            _current.reset(token)
