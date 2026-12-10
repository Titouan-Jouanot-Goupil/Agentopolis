"""Pure helpers for recording safe settings.toml change summaries."""

from __future__ import annotations

import hashlib
import json
import tomllib
from datetime import UTC, datetime

SENSITIVE_PARTS = ("paid", "api_key", "apikey", "provider", "cost")
# Secret-like keys: their changes still alert, but their values are never kept or shown, only "(hidden)".
SECRET_PARTS = ("api_key", "apikey", "token", "secret", "password", "passwd", "credential", "private_key")
HIDDEN = "(hidden)"


def _flatten(table: dict, prefix: str = "") -> dict[str, object]:
    out = {}
    for key, value in table.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            out.update(_flatten(value, name))
        else:
            out[name] = value
    return out


def secret_key(key: str) -> bool:
    folded = key.casefold()
    return any(part in folded for part in SECRET_PARTS) or folded.endswith("key")


def _sensitive(key: str) -> bool:
    folded = key.casefold()
    return secret_key(key) or any(part in folded for part in SENSITIVE_PARTS)


def shown(key: str, value: object) -> object:
    """A value as it may be stored or shown: secret-like keys only say that they are set."""
    return (HIDDEN if value is not None else None) if secret_key(key) else value


def settings_diff(previous: dict | None, content: bytes, at: str | None = None) -> tuple[dict, dict | None]:
    """Return a value-safe snapshot and an entry when content differs.

    Ordinary values are retained only as hashes. Values are retained for explicitly
    sensitive-named settings so a later change can report their old and new values,
    except secret-like keys (api keys, tokens, passwords): those are kept as "(hidden)".
    """
    digest = hashlib.sha256(content).hexdigest()
    stamp = at or datetime.now(UTC).isoformat()
    try:
        values = _flatten(tomllib.loads(content.decode("utf-8")))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        current = {"sha256": digest, "keys": {}, "sensitive_values": {}, "parse_error": True}
        if previous and previous.get("sha256") == digest and previous.get("parse_error"):
            return current, None
        return current, {"at": stamp, "changed_keys": ["<parse error>"], "alert": True,
                         "error": "settings.toml could not be parsed"}

    keys = {key: hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                           separators=(",", ":")).encode()).hexdigest()
            for key, value in values.items()}
    sensitive_values = {key: shown(key, value) for key, value in values.items() if _sensitive(key)}
    current = {"sha256": digest, "keys": keys, "sensitive_values": sensitive_values}
    if previous is None:
        return current, None
    old_keys = previous.get("keys", {})
    changed = sorted(key for key in set(old_keys) | set(keys) if old_keys.get(key) != keys.get(key))
    if not changed and previous.get("sha256") == digest:
        return current, None
    changed_sensitive = {}
    for key in changed:
        if _sensitive(key):
            changed_sensitive[key] = {"old": shown(key, previous.get("sensitive_values", {}).get(key)),
                                      "new": sensitive_values.get(key)}
    entry = {"at": stamp, "changed_keys": changed, "alert": bool(changed_sensitive)}
    if changed_sensitive:
        entry["values"] = changed_sensitive
    return current, entry
