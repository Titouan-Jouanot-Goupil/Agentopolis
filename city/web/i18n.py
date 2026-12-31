"""The website's languages.

English is the source. Templates write `{% trans n=jobs | length %}{{ n }} jobs{% endtrans %}`
(Jinja's own block: its key is "%(n)s jobs", HTML inside is kept, `{% pluralize %}` works) or
`{{ _("Send") }}` inside an expression; Python writes `tr("Send")`, with values in braces:
`tr("{n} min ago", n=3)`. Each other language is one file, `city/web/locales/<code>.json`:
{"name": "Français", "strings": {"Send": "Envoyer"}}. Dropping a file there adds the language
and its button; a text it lacks stays in English.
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


def _gettext(text: str) -> str:
    return LANGUAGES[current()]["strings"].get(text, text)


def _ngettext(one: str, many: str, n: int) -> str:
    """French counts 0 as singular, English does not; other languages use the English rule."""
    single = n < 2 if current() == "fr" else n == 1
    return _gettext(one if single else many)


# What the scripts in static/ write themselves, through cityText() in pwa.js.
SCRIPT_TEXTS = (
    "Copied",
    "Select and copy",
    "Push notifications are not supported here. On iPhone, open the city from its Home Screen app (iOS 16.4 or later).",
    "Asking for permission...",
    "Notifications are blocked for this site: allow them in the browser or phone settings, then press Enable again.",
    "Notification permission was not granted.",
    "Preparing the service worker...",
    "The service worker is not active yet: reload the page, then press Enable again.",
    "Registering this phone...",
    "Notifications enabled on this phone. Press \"Send test\" to check.",
    "Notifications disabled.",
    "Test sent.",
    "Stop dictation",
    "🎙 Dictate",
)


def script_texts() -> dict[str, str]:
    """The current language's SCRIPT_TEXTS; empty in English."""
    strings = LANGUAGES[current()]["strings"]
    return {t: strings[t] for t in SCRIPT_TEXTS if t in strings}


def install(env) -> None:
    """Give a Jinja environment `{% trans %}`, `_()`, `language()` and `languages()`."""
    env.policies["ext.i18n.trimmed"] = True              # a line break in a template is a space
    env.add_extension("jinja2.ext.i18n")
    env.install_gettext_callables(_gettext, _ngettext, newstyle=True)
    env.globals.update({"_": tr, "language": current, "languages": others, "script_texts": script_texts})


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
