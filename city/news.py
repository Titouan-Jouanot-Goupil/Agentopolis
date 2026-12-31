"""What changed in the city, for the "What's new" page: the version rows of
CHANGELOG.md's table, with the day each row entered git (README-LARGE.md's Status until 0.9.92).

CHANGELOG.md and .git are not in the image, so the Dockerfile runs this file as a
script in the stage that has them (standard library only: nothing else of the city is
installed there) and the image gets the result as one JSON file ($CITY_NEWS). Outside an
image the table is read straight from the checkout, without dates.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

# "| 9.84 | The whole website in French: ... | Built |". Whole phases ("| 7 |") and
# "Unreleased" rows have no version, so they never match.
ROW_RE = re.compile(r"^\|\s*(\d{1,3}\.\d{1,4})\s*\|\s*(.*\S)\s*\|[^|]*\|\s*$")
ADDED_RE = re.compile(r"^\+\|\s*(\d{1,3}\.\d{1,4})\s*\|")
SPLIT_RE = re.compile(r":\s|;\s|\.\s|\s\(")
MIN_TITLE_WORDS = 4


def plain(text: str) -> str:
    """Markdown of a table cell as plain text."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", text.replace("**", "").replace("`", "")).strip()


def title_of(text: str, words: int = MIN_TITLE_WORDS) -> str:
    """The start of a row as its headline: up to the first stop that leaves a real phrase."""
    for stop in SPLIT_RE.finditer(text):
        head = text[:stop.start()]
        if len(head.split()) >= words and head != "Fix":
            break
    else:
        head = text.rstrip(".")
    first = head.split(" ", 1)[0]
    return head[:1].upper() + head[1:] if first.isalpha() else head     # a setting's name keeps its case


def for_members(entries: list[dict]) -> list[dict]:
    """The subjects alone, without the settings, files and commands the rows explain."""
    out = []
    for e in entries:
        subjects = [title_of(item["text"], 1) for item in e["items"]]
        shown = [s for s in dict.fromkeys(subjects) if not re.search(r"[_/#=\[]", s)]
        if shown:
            out.append({**e, "items": [{"title": s, "text": s} for s in shown]})
    return out


def parse(readme: str, dates: dict[str, str] | None = None) -> list[dict]:
    """[{"version": "0.9.84", "date": "2026-12-22" or None, "items": [{"title", "text"}]}],
    newest first. A row that does not read as one is left out."""
    versions: dict[str, dict] = {}
    for line in readme.splitlines():
        found = ROW_RE.match(line)
        text = plain(found.group(2)) if found else ""
        if not text:
            continue
        number = found.group(1)
        entry = versions.setdefault(number, {"version": f"0.{number}", "date": (dates or {}).get(number), "items": []})
        entry["items"].append({"title": title_of(text), "text": text})
    return [versions[n] for n in sorted(versions, key=lambda n: [int(x) for x in n.split(".")], reverse=True)]


def dates_from_log(log: str) -> dict[str, str]:
    """The day each version's row first appeared, from `git log --reverse -p` whose
    commits start with "@YYYY-MM-DD"."""
    out: dict[str, str] = {}
    day = None
    for line in log.splitlines():
        if re.fullmatch(r"@\d{4}-\d{2}-\d{2}", line):
            day = line[1:]
        elif day and (found := ADDED_RE.match(line)):
            out.setdefault(found.group(1), day)
    return out


def build(repo: Path) -> list[dict]:
    """The page's data from a checkout; without git, the same rows without dates."""
    try:
        done = subprocess.run(
            ["git", "-c", "safe.directory=*", "log", "--reverse", "--format=@%cs", "-m", "-p", "--", "README-LARGE.md",
             "CHANGELOG.md"],
            cwd=repo, capture_output=True, text=True, errors="replace", timeout=120)
        log = done.stdout if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        log = ""
    return parse((repo / "CHANGELOG.md").read_text(encoding="utf-8"), dates_from_log(log))


@lru_cache(maxsize=1)
def news() -> list[dict]:
    """Read once per process: a new version arrives with a new image. [] when missing."""
    path = os.environ.get("CITY_NEWS")
    try:
        if path:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        return parse((Path(__file__).resolve().parents[1] / "CHANGELOG.md").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def latest() -> str:
    """The newest version on the page, "" when there is none."""
    entries = news()
    return str(entries[0].get("version") or "") if entries else ""


if __name__ == "__main__":
    json.dump(build(Path(sys.argv[1])), sys.stdout, ensure_ascii=False)
