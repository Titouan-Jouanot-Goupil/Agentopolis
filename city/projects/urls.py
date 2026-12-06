"""Git URLs the city may clone, and project names.

Only HTTPS and SSH URLs on a host in the allowlist (settings.git_hosts) are
accepted. No credentials in the URL, no local paths, no other protocols.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_PATH_RE = re.compile(r"^[A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)+$")
_SCP_RE = re.compile(r"^git@([^:/]+):(.+)$")
MAX_URL = 300


class UrlError(ValueError):
    pass


@dataclass(frozen=True)
class GitUrl:
    url: str        # normalized, safe to pass to git after "--"
    scheme: str     # https | ssh
    host: str
    path: str       # owner/repo(.git)

    @property
    def suggested_name(self) -> str:
        return name_from_path(self.path)


def parse_git_url(raw: str, allowed_hosts: list[str]) -> GitUrl:
    url = (raw or "").strip()
    if not url:
        raise UrlError("enter a git URL")
    if len(url) > MAX_URL or any(c.isspace() or ord(c) < 32 for c in url):
        raise UrlError("this URL is too long or has spaces in it")
    if url.startswith("-"):
        raise UrlError("not a git URL")

    if url.startswith("https://"):
        scheme, rest = "https", url[len("https://"):]
        hostport, _, path = rest.partition("/")
        if "@" in hostport:
            raise UrlError("put no user name or token in the URL: pick a saved credential instead")
        host = hostport
    elif url.startswith("ssh://"):
        scheme, rest = "ssh", url[len("ssh://"):]
        hostport, _, path = rest.partition("/")
        user, at, host = hostport.rpartition("@")
        if at and user != "git":
            raise UrlError("SSH URLs must use the git user (git@host)")
        if not at:
            raise UrlError("SSH URLs must use the git user (git@host)")
    else:
        m = _SCP_RE.match(url)
        if not m:
            raise UrlError("use an HTTPS URL (https://github.com/you/repo.git) or an SSH one (git@github.com:you/repo.git)")
        scheme, host, path = "ssh", m.group(1), m.group(2)

    host = host.lower()
    if ":" in host:
        raise UrlError("custom ports are not supported")
    if not _HOST_RE.match(host):
        raise UrlError("invalid host name")
    if host not in allowed_hosts:
        raise UrlError(f"host not allowed: {host} (allowed: {', '.join(allowed_hosts) or 'none'})")
    path = path.strip("/")
    if not _PATH_RE.match(path) or any(part in (".", "..") for part in path.split("/")):
        raise UrlError("the URL needs a repository path such as owner/repo.git")

    normalized = f"https://{host}/{path}" if scheme == "https" else f"git@{host}:{path}"
    return GitUrl(normalized, scheme, host, path)


def name_from_path(path: str) -> str:
    last = path.rstrip("/").rsplit("/", 1)[-1]
    if last.endswith(".git"):
        last = last[:-4]
    name = re.sub(r"[^a-z0-9-]+", "-", last.lower()).strip("-")[:40].strip("-")
    return name or "project"


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise UrlError("project names use 1 to 40 lowercase letters, digits or '-', starting with a letter or digit")
    return name
