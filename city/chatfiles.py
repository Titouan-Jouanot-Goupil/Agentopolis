"""Files in the chat, both ways. A person's files travel with the question; the worker finds the
conversation's files in /files/in and puts what it wants to send in /files/out.

Both sides are untrusted. Names are cleaned before they touch a disk or a page, sizes and counts
are capped, a file that is not a plain file (a link, a folder) is ignored, and what a worker sends
is searched for secrets like its answer (city/chatguard.py), inside zip-based documents too. The
website only ever serves a file as a download, to the person whose conversation it is.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import unicodedata
import zipfile
from pathlib import Path

from city import chatguard

MAX_FILES = 5                               # per message, each way
MAX_SENT = 8 * 1024 * 1024                  # a question's files together (nginx takes 10 MB a request)
MAX_BACK = 10 * 1024 * 1024                 # one file of an answer
MAX_BACK_ALL = 20 * 1024 * 1024             # an answer's files together
MAX_GIVEN = 20 * 1024 * 1024                # the conversation's files given to a worker, the newest first
MAX_KEPT = 100 * 1024 * 1024                # per person: past it, the oldest go first
KEEP_DAYS = 30
IN, OUT = "files-in", "files-out"           # in the job's logs folder; mounted at /files/in and /files/out
MOUNT = "/files"
# The type a download is announced with; every other one is only bytes.
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
         ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".csv": "text/csv; charset=utf-8"}


def clean_name(name: str) -> str:
    """A file name that is safe on a disk, in a header and on a page."""
    name = unicodedata.normalize("NFC", str(name)).replace("\\", "/").split("/")[-1]
    name = "".join(c if c.isprintable() and c not in '<>:"|?*`$' else "_" for c in name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    stem, dot, ext = name.rpartition(".")
    if dot and stem and len(ext) <= 10:
        return f"{stem[:80].rstrip()}.{ext}"
    return name[:90] or "file"


def unique_names(names: list[str]) -> list[str]:
    """The same names, two equal ones told apart: plan.pdf, plan (2).pdf."""
    seen: set[str] = set()
    out = []
    for name in names:
        stem, dot, ext = name.rpartition(".") if "." in name else (name, "", "")
        new, n = name, 1
        while new.lower() in seen:
            n += 1
            new = f"{stem} ({n}){dot}{ext}"
        seen.add(new.lower())
        out.append(new)
    return out


def given(rows: list[dict]) -> list[dict]:
    """The files a worker gets, from the conversation's (newest first): as many as fit, each with
    the name it has in /files/in ("as")."""
    left, out = MAX_GIVEN, []
    for row in rows:
        if row["size"] <= left:
            out.append(row)
            left -= row["size"]
    return [{**row, "as": name} for row, name in zip(out, unique_names([r["name"] for r in out]), strict=True)]


def lay_out(folder: Path, files: list[tuple[str, bytes]]) -> tuple[Path, Path]:
    """The two folders of one run, fresh: an earlier run's files are not this one's."""
    from city.dispatcher.helpers import write_file_safely

    clear(folder)
    for name in (IN, OUT):
        (folder / name).mkdir()
        os.chmod(folder / name, 0o770)              # the worker is in the group, whatever the umask says
    for name, data in files:
        write_file_safely(folder / IN, name, data)
    return folder / IN, folder / OUT


def clear(folder: Path) -> None:
    for name in (IN, OUT):
        path = folder / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path, ignore_errors=True)


def pick_up(folder: Path) -> tuple[list[tuple[str, bytes]], list[str]]:
    """(what the worker wants to send, the names left out: too big, too many)."""
    from city.dispatcher.helpers import read_file_safely

    out = folder / OUT
    if out.is_symlink() or not out.is_dir():
        return [], []
    names = sorted(e.name for e in os.scandir(out) if e.is_file(follow_symlinks=False) and not e.name.startswith("."))
    files, refused, left = [], [], MAX_BACK_ALL
    for name in names:
        data = read_file_safely(out, name, min(MAX_BACK, left)) if len(files) < MAX_FILES else None
        if data is None:
            refused.append(clean_name(name))
        elif data:
            files.append((clean_name(name), data))
            left -= len(data)
    return list(zip(unique_names([n for n, _ in files]), [d for _, d in files], strict=True)), refused


def screen(files: list[tuple[str, bytes]], canary: str | None) -> list[str]:
    """What looks like a leak in the files' names and contents."""
    reasons: list[str] = []
    for name, data in files:
        for text in (name, *_texts(data)):
            _, found = chatguard.screen(text, canary)
            reasons += [f"{r} in a file" for r in found if r not in chatguard.WORDS_ONLY]
    return list(dict.fromkeys(reasons))


def _texts(data: bytes):
    yield data.decode("utf-8", "ignore")
    if data[:2] != b"PK":
        return
    try:                                            # docx, xlsx, odt, zip: the text is compressed
        left = MAX_BACK_ALL
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for entry in archive.infolist()[:500]:
                with archive.open(entry) as f:
                    part = f.read(min(left, MAX_BACK))
                left -= len(part)
                yield part.decode("utf-8", "ignore")
                if left <= 0:
                    return
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, ValueError):
        return                                      # not a zip after all, or a locked one: read as it is above
