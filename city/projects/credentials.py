"""Saved git credentials, one JSON file each in /srv/city/secrets/git (the folder
2770, its files 640: the city's containers read them through group 0).

ssh:   a deploy key the city makes (ed25519). Only its public half is ever shown:
       paste it into the repository's deploy keys, read-only unless workers must push.
       Use the repository's SSH URL (git@gitlab.com:you/repo.git).
token: an HTTPS token for one host, such as a GitLab project access token or deploy
       token, or a GitHub fine-grained token, limited to the repository and to reading it.
       Git gets it from a credential helper: never in a URL, an argument or .git/config.

The website writes them (Settings, Git credentials) and never shows a token or a
private key again. The dispatcher mounts one, read-only, into the git container of
a check, clone or fetch that needs it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
USER_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,100}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=:-]{8,500}$")
KINDS = ("ssh", "token")
MAX_FILE = 20_000


class CredentialError(Exception):
    pass


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise CredentialError("a credential name is lowercase letters, digits and dashes (40 at most)")
    return name


def path_of(root: str | Path, name: str) -> Path:
    """The credential's file. Raises CredentialError when the name is invalid or the file
    is missing, a link or not a regular file."""
    path = Path(root) / f"{check_name(name)}.json"
    if path.is_symlink() or not path.is_file():
        raise CredentialError(f"no saved git credential named {name}")
    return path


def load(path: str | Path) -> dict:
    p = Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_FILE:
        raise CredentialError("the credential file is not readable")
    try:
        data = json.loads(p.read_text())
    except ValueError:
        raise CredentialError("the credential file is not valid JSON") from None
    if not isinstance(data, dict) or data.get("kind") not in KINDS:
        raise CredentialError("the credential file has no known kind")
    return data


def public(name: str, data: dict) -> dict:
    """What the website may show: never the token or the private key."""
    out = {"name": name, "kind": data.get("kind"), "created_at": data.get("created_at"),
           "created_by": data.get("created_by")}
    if data.get("kind") == "ssh":
        out["public_key"] = data.get("public_key", "")
    else:
        out["host"], out["username"] = data.get("host", ""), data.get("username", "")
    return out


def list_all(root: str | Path) -> list[dict]:
    d = Path(root)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.json")):
        name = f.name[:-5]
        if not NAME_RE.match(name) or f.is_symlink() or not f.is_file():
            continue                                  # a link is never used: not listed either
        try:
            out.append(public(name, load(f)))
        except (CredentialError, OSError):
            out.append({"name": name, "kind": "unreadable"})
    return out


def _write(root: str | Path, name: str, data: dict) -> None:
    """Write the file once, mode 640: never over an existing credential."""
    d = Path(root)
    if not d.is_dir():
        raise CredentialError(f"{d} is missing: run ops/make-secrets.sh, or create it (mode 2770)")
    final = d / f"{check_name(name)}.json"
    if final.exists() or final.is_symlink():
        raise CredentialError(f"a credential named {name} already exists")
    tmp = d / f".{name}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        os.fchmod(fd, 0o640)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, final)              # fails if the name was taken meanwhile
    except FileExistsError:
        raise CredentialError(f"a credential named {name} already exists") from None
    finally:
        tmp.unlink(missing_ok=True)


def stamp(by: str | None) -> dict:
    return {"created_at": datetime.now(UTC).isoformat(timespec="seconds"), "created_by": by}


def save_token(root: str | Path, name: str, host: str, username: str, token: str, allowed_hosts: list[str],
               by: str | None = None) -> dict:
    host = (host or "").strip().lower()
    if host not in allowed_hosts:
        raise CredentialError(f"host not allowed: {host or 'none'} (allowed: {', '.join(allowed_hosts)})")
    username = (username or "").strip()
    if not USER_RE.match(username):
        raise CredentialError("enter the token's user name (for a GitLab project access token, any name works)")
    token = (token or "").strip()
    if not TOKEN_RE.match(token):
        raise CredentialError("this does not look like a token (8 to 500 letters, digits and . _ - ~ + / = :)")
    data = {"kind": "token", "host": host, "username": username, "token": token, **stamp(by)}
    _write(root, name, data)
    return public(name, data)


def create_key(root: str | Path, name: str, by: str | None = None) -> dict:
    """A new ed25519 key pair, made with ssh-keygen in a private temporary folder."""
    name = check_name(name)
    if (Path(root) / f"{name}.json").exists():
        raise CredentialError(f"a credential named {name} already exists")
    with tempfile.TemporaryDirectory(prefix="city-key-") as tmp:
        key = Path(tmp) / "key"
        try:
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"agentopolis-{name}",
                            "-f", str(key)], check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CredentialError(f"ssh-keygen failed: {type(exc).__name__}") from None
        data = {"kind": "ssh", "private_key": key.read_text(), "public_key": key.with_suffix(".pub").read_text().strip(),
                **stamp(by)}
    _write(root, name, data)
    return public(name, data)


def delete(root: str | Path, name: str) -> None:
    path_of(root, name).unlink()


def check_fits(root: str | Path, name: str, scheme: str, host: str) -> None:
    """Refuse a credential that cannot work for this URL."""
    data = load(path_of(root, name))
    if data["kind"] == "ssh" and scheme != "ssh":
        raise CredentialError(f"{name} is a deploy key: use the repository's SSH URL (git@{host}:owner/repo.git)")
    if data["kind"] == "token":
        if scheme != "https":
            raise CredentialError(f"{name} is an HTTPS token: use the repository's HTTPS URL")
        if data.get("host") != host:
            raise CredentialError(f"{name} is a token for {data.get('host')}, not {host}")
