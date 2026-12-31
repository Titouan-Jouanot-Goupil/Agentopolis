"""Aggregate token counts from Claude Code transcripts without copying their content."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Iterable

FIELDS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_input_tokens": "cache_read",
    "cache_creation_input_tokens": "cache_write",
}


def aggregate_lines(lines: Iterable[str], today: date | None = None) -> dict[str, dict[str, int]]:
    """Return daily token totals from assistant records; ignore malformed/invalid records."""
    today = today or datetime.now(UTC).date()
    first_day = today - timedelta(days=29)
    totals: dict[str, dict[str, int]] = {}
    seen: set[tuple[str, str]] = set()
    for line in lines:
        try:
            record = json.loads(line)
            if not isinstance(record, dict) or record.get("type") != "assistant":
                continue
            stamp = record.get("timestamp")
            if not isinstance(stamp, str):
                continue
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            day = when.astimezone(UTC).date()
            if day < first_day or day > today:
                continue
            usage = record.get("message", {}).get("usage")
            if not isinstance(usage, dict):
                continue
            message_id = record.get("message", {}).get("id")
            if isinstance(message_id, str) and message_id:
                request_id = record.get("requestId") or record.get("request_id")     # a session, an automatic run
                key = (str(request_id or ""), message_id)
                if key in seen:
                    continue
                seen.add(key)
            row = totals.setdefault(day.isoformat(), {name: 0 for name in FIELDS.values()})
            for source, target in FIELDS.items():
                value = usage.get(source, 0)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    row[target] += value
        except (ValueError, TypeError, AttributeError):
            continue
    return dict(sorted(totals.items()))


def aggregate_files(folders: Iterable[Path], today: date | None = None) -> dict[str, dict[str, int]]:
    """Read transcript lines and retain only their numeric usage fields and dates."""
    def lines():
        for folder in folders:
            try:
                for path in folder.rglob("*.jsonl"):
                    try:
                        with path.open(encoding="utf-8") as source:
                            yield from source
                    except (OSError, UnicodeError):
                        continue
            except OSError:
                continue
    return aggregate_lines(lines(), today)


def write_aggregate(path: Path, data: dict[str, dict[str, int]]) -> None:
    """Atomically publish the small aggregate file for the web container."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".usage-", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, separators=(",", ":"), sort_keys=True)
            output.write("\n")
        os.chmod(temporary, 0o640)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def update(folders: Iterable[Path], output: Path, today: date | None = None) -> None:
    """folders: the sessions' transcripts, and the automatic runs' (~/reviews), which are kept apart."""
    write_aggregate(output, aggregate_files(folders, today))
