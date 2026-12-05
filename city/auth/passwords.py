"""Password rule and Argon2 hashing.

Rule: at least 20 characters, with letters, digits and symbols.
Only Argon2 hashes are ever stored.
"""

from __future__ import annotations

import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_LENGTH = 20
GENERATED_LENGTH = 32
_SYMBOLS = "!#$%&()*+,-./:;<=>?@[]^_{|}~"

_hasher = PasswordHasher()  # argon2id with the library's RFC 9106 defaults


def problems(password: str) -> list[str]:
    """Every reason the password breaks the rule. An empty list means it is accepted."""
    found = []
    if len(password) < MIN_LENGTH:
        found.append(f"at least {MIN_LENGTH} characters (got {len(password)})")
    if not any(c.isalpha() for c in password):
        found.append("at least one letter")
    if not any(c.isdigit() for c in password):
        found.append("at least one digit")
    if not any(is_symbol(c) for c in password):
        found.append("at least one symbol")
    return found


def is_symbol(c: str) -> bool:
    return not (c.isalnum() or c.isspace())


def hash_password(password: str) -> str:
    if problems(password):
        raise ValueError("password does not meet the rule")
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# Verified against when the account does not exist, so a missing account
# takes as long to refuse as a wrong password.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(24))


def verify_dummy(password: str) -> None:
    verify_password(_DUMMY_HASH, password)


def generate_password(length: int = GENERATED_LENGTH) -> str:
    """A random password that always meets the rule."""
    if length < MIN_LENGTH:
        raise ValueError("generated passwords must meet the length rule")
    alphabet = string.ascii_letters + string.digits + _SYMBOLS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if not problems(pw):
            return pw
