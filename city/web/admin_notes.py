"""Extract and format the planner's notes for the admin."""
from __future__ import annotations

import re

MAX_SECTION = 50_000
_PART = re.compile(r"`([^`]+)`|(https://[^\s]+)")


def extract(text: str) -> str:
    """Return the section after the exact admin heading, bounded in size."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line == "## For the admin":
            section = []
            for following in lines[index + 1:]:
                if following.startswith("## "):
                    break
                section.append(following)
            return "\n".join(section).strip()[:MAX_SECTION]
    return ""


def _parts(text: str) -> list[dict[str, str]]:
    parts: list[dict[str, str]] = []
    pos = 0
    for match in _PART.finditer(text):
        if match.start() > pos:
            parts.append({"text": text[pos:match.start()]})
        if match.group(1) is not None:
            parts.append({"code": match.group(1)})
        else:
            url = match.group(2).rstrip(".;)")
            if url:
                parts.append({"link": url})
            suffix = match.group(2)[len(url):]
            if suffix:
                parts.append({"text": suffix})
        pos = match.end()
    if pos < len(text):
        parts.append({"text": text[pos:]})
    return parts


def blocks(section: str) -> list[dict]:
    """Split notes into paragraphs and unordered lists with safe text parts."""
    result: list[dict] = []
    paragraph: list[str] = []
    items: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            result.append({"type": "paragraph", "parts": _parts(" ".join(paragraph))})
            paragraph.clear()

    def flush_list() -> None:
        if items:
            result.append({"type": "list", "items": [_parts(item) for item in items]})
            items.clear()

    for line in section.splitlines():
        if not line.strip():
            flush_paragraph()
            flush_list()
        elif line.startswith("- "):
            flush_paragraph()
            items.append(line[2:].strip())
        elif items and line.startswith("  "):
            items[-1] += " " + line.strip()
        else:
            flush_list()
            paragraph.append(line.strip())
    flush_paragraph()
    flush_list()
    return result
