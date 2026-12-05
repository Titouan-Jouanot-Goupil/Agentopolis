"""CSRF tokens.

Signed in: the token is stored with the session and must come back in every
form and API call. Before sign-in (the login form): a signed double-submit
token, set as a cookie and echoed in the form.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

PRE_COOKIE_NAME = "city_csrf"
FORM_FIELD = "csrf"
HEADER = "x-csrf-token"


class PreSessionCsrf:
    def __init__(self, session_key: str):
        self._key = hashlib.sha256(b"csrf:" + session_key.encode()).digest()

    def new(self) -> str:
        nonce = secrets.token_urlsafe(24)
        return f"{nonce}.{self._sign(nonce)}"

    def valid(self, cookie: str | None, submitted: str | None) -> bool:
        if not cookie or not submitted or len(cookie) > 200:
            return False
        if not hmac.compare_digest(cookie, submitted):
            return False
        nonce, _, sig = cookie.partition(".")
        return bool(nonce) and hmac.compare_digest(sig, self._sign(nonce))

    def _sign(self, nonce: str) -> str:
        return hmac.new(self._key, nonce.encode(), hashlib.sha256).hexdigest()


def session_token_valid(expected: str, submitted: str | None) -> bool:
    return bool(submitted) and hmac.compare_digest(expected, submitted)
