"""Secret patterns shared by the status reporter (redaction) and the pre-push
check (blocking). Standard library only: it must work when Docker is down."""

from __future__ import annotations

import re

# High-confidence token shapes: a match means a real secret, so pre-push blocks it.
TOKEN_PATTERNS = [
    ("private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("GitLab token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("Anthropic/OpenAI key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("URL credentials", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]{3,}@")),
    ("API key assignment", re.compile(r"\bANTHROPIC_API_KEY\s*=\s*['\"]?[A-Za-z0-9_-]{8,}")),
]

# Wider net for reports: these may be harmless, but reports never need them.
REDACT_PATTERNS = TOKEN_PATTERNS + [
    ("bearer", re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("cookie header", re.compile(r"(?im)^(\s*(?:set-)?cookie\s*:).*$")),
    ("session cookie", re.compile(r"\bcity_(?:session|csrf)=[^;\s]+")),
    ("key=value", re.compile(
        r"(?i)\b((?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|credential)s?"
        r"[\"']?\s*[:=]\s*)[\"']?[^\s\"',;]+")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
]

REDACTED = "[REDACTED]"


def redact(text: str) -> str:
    for name, pattern in REDACT_PATTERNS:
        if name == "key=value":
            text = pattern.sub(lambda m: m.group(1) + REDACTED, text)
        elif name in ("cookie header", "bearer"):
            text = pattern.sub(lambda m: m.group(1) + " " + REDACTED, text)
        elif name == "URL credentials":
            text = pattern.sub(lambda m: m.group(0).split("://")[0] + "://" + REDACTED + "@", text)
        else:
            text = pattern.sub(REDACTED, text)
    return text


def find_tokens(text: str) -> list[tuple[str, int]]:
    """[(kind, line number)] for every high-confidence secret in text."""
    found = []
    for name, pattern in TOKEN_PATTERNS:
        for m in pattern.finditer(text):
            found.append((name, text.count("\n", 0, m.start()) + 1))
    return sorted(found, key=lambda f: f[1])


# Files that must never be committed, whatever they contain.
FORBIDDEN_FILES = re.compile(
    r"(^|/)(\.env(\..+)?|settings\.toml|secrets/.*|id_(rsa|ed25519|ecdsa)(\.pub)?|.*\.(pem|key|p12|pfx))$"
)
ALLOWED_FILES = re.compile(r"(^|/)(settings\.example\.toml|\.env\.example)$")


def forbidden_file(path: str) -> bool:
    return bool(FORBIDDEN_FILES.search(path)) and not ALLOWED_FILES.search(path)
