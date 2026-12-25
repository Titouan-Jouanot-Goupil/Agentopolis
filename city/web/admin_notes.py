"""Extract and format the planner's notes for the admin."""
from __future__ import annotations

import re
import textwrap

MAX_SECTION = 50_000
_PART = re.compile(r"`([^`]+)`|(https://[^\s]+)|\*\*([^*]+)\*\*")
_NUMBERED = re.compile(r"^\d+\.\s+")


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
        elif match.group(3) is not None:
            parts.append({"strong": match.group(3)})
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
    """Split notes into paragraphs, bullet and numbered lists, and command blocks
    (```-fenced, shown with a Copy button), with safe text parts."""
    result: list[dict] = []
    paragraph: list[str] = []
    items: list[str] = []
    kind = "list"
    start = 1                                             # the first number of a numbered list
    code: list[str] | None = None

    def flush_paragraph() -> None:
        if paragraph:
            result.append({"type": "paragraph", "parts": _parts(" ".join(paragraph))})
            paragraph.clear()

    def flush_list() -> None:
        if items:
            result.append({"type": kind, "items": [_parts(item) for item in items], "start": start})
            items.clear()

    for line in section.splitlines():
        stripped = line.strip()
        if code is not None:
            if stripped.startswith("```"):
                result.append({"type": "code", "text": textwrap.dedent("\n".join(code)).strip("\n")})
                code = None
            else:
                code.append(line)
            continue
        if stripped.startswith("```"):
            flush_paragraph()
            flush_list()
            code = []
        elif not stripped:
            flush_paragraph()
            flush_list()
        elif re.fullmatch(r"\*\*[^*]+\*\*", stripped):         # a line that is only bold: an item's title
            flush_paragraph()
            flush_list()
            result.append({"type": "title", "parts": _parts(stripped[2:-2])})
        elif line.startswith("- ") or _NUMBERED.match(line):
            flush_paragraph()
            new_kind = "list" if line.startswith("- ") else "numbered"
            if items and new_kind != kind:
                flush_list()
            if not items and new_kind == "numbered":
                start = int(line.split(".", 1)[0])
            kind = new_kind
            items.append(line[2:].strip() if new_kind == "list" else _NUMBERED.sub("", line, count=1).strip())
        elif items and line.startswith("  "):
            items[-1] += " " + stripped
        else:
            flush_list()
            paragraph.append(stripped)
    if code is not None:                                  # an unclosed fence: keep what was written
        result.append({"type": "code", "text": textwrap.dedent("\n".join(code)).strip("\n")})
    flush_paragraph()
    flush_list()
    return result


def _block_text(block: dict) -> str:
    if block["type"] == "code":
        return block["text"]
    groups = block.get("items") or [block.get("parts") or []]
    return " ".join(str(p.get("text") or p.get("code") or p.get("link") or p.get("strong") or "")
                    for parts in groups for p in parts)


def hide_done(all_blocks: list[dict], done: list[str], issues_repo: str = "") -> tuple[list[dict], int]:
    """Drop the items (a title and the blocks after it) whose GitHub issues and pull requests
    are all closed (city/tester/admin_items.py); returns (visible blocks, items hidden)."""
    from city.tester.admin_items import refs

    done_set, visible, hidden = set(done), [], 0
    item: list[dict] = []

    def flush() -> None:
        nonlocal hidden
        if not item:
            return
        found = refs(" ".join(_block_text(b) for b in item), issues_repo)
        if item[0]["type"] == "title" and found and set(found) <= done_set:
            hidden += 1
        else:
            visible.extend(item)
        item.clear()

    for block in all_blocks:
        if block["type"] == "title":
            flush()
        item.append(block)
    flush()
    return visible, hidden
