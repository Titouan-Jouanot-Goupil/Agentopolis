"""New releases of the third-party tools the city pins, for the Security page.

Notify only (the admin's decision): the city never edits its own repo. Each
pinned version (an `ARG <TOOL>_VERSION=` line in a Dockerfile) is compared with
the newest upstream release; a newer one shows with the date its 7-day
cool-down ends, and the admin bumps the pin (and its SHA-256) in a Claude Code
session. Why the cool-down: a poisoned release is usually found and pulled
within days, as happened to Trivy in March 2026.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx

COOLDOWN = timedelta(days=7)
UA = {"User-Agent": "agentopolis-security (release check)", "Accept": "application/json"}

# pin ARG -> (tool name, source, where, tag prefix to strip)
SOURCES = {
    "CLAUDE_VERSION": ("Claude Code", "npm", "@anthropic-ai/claude-code", ""),
    "TTYD_VERSION": ("ttyd", "github", "tsl0922/ttyd", ""),
    "CODEX_VERSION": ("Codex CLI", "github", "openai/codex", "rust-v"),
    "COPILOT_VERSION": ("Copilot CLI", "npm", "@github/copilot", ""),
    "ANTIGRAVITY_VERSION": ("Antigravity CLI", "github", "google-antigravity/antigravity-cli", ""),
    "AIDER_VERSION": ("Aider", "pypi", "aider-chat", ""),
    "OLLAMA_VERSION": ("Ollama", "github", "ollama/ollama", "v"),
    "TRIVY_VERSION": ("Trivy", "github", "aquasecurity/trivy", "v"),
    "COMPOSE_VERSION": ("Docker Compose", "github", "docker/compose", "v"),
    "BUILDX_VERSION": ("Docker Buildx", "github", "docker/buildx", "v"),
    "DOCKER_VERSION": ("Docker CLI", "daemon", "", ""),
    "ZAP_VERSION": ("ZAP", "github", "zaproxy/zaproxy", "v"),
    "NUCLEI_VERSION": ("Nuclei", "github", "projectdiscovery/nuclei", "v"),
}


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


async def latest(client: httpx.AsyncClient, source: str, where: str, prefix: str,
                 daemon_version: str = "") -> tuple[str, datetime | None]:
    if source == "github":
        r = await client.get(f"https://api.github.com/repos/{where}/releases/latest")
        r.raise_for_status()
        data = r.json()
        tag = str(data.get("tag_name") or "")
        return (tag[len(prefix):] if prefix and tag.startswith(prefix) else tag), _when(data.get("published_at"))
    if source == "pypi":
        r = await client.get(f"https://pypi.org/pypi/{where}/json")
        r.raise_for_status()
        data = r.json()
        version = str(data["info"]["version"])
        files = data.get("releases", {}).get(version) or []
        return version, _when(files[0].get("upload_time_iso_8601")) if files else None
    if source == "npm":
        r = await client.get(f"https://registry.npmjs.org/{where.replace('/', '%2F')}")
        r.raise_for_status()
        data = r.json()
        version = str(data.get("dist-tags", {}).get("latest") or "")
        return version, _when((data.get("time") or {}).get(version))
    if source == "daemon":                 # the CLI should match the daemon it drives
        return daemon_version, None
    raise ValueError(source)


def _key(version: str) -> tuple:
    parts = []
    for p in version.replace("-", ".").split("."):
        parts.append((0, int(p)) if p.isdigit() else (1, p))
    return tuple(parts)


def newer(candidate: str, installed: str) -> bool:
    return bool(candidate) and candidate != installed and _key(candidate) > _key(installed)


def _numeric_version(value: str) -> tuple[int, ...] | None:
    parts = value.split(".")
    if not parts or any(not p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


async def check_city_release(client: httpx.AsyncClient, repo: str, current_version: str,
                             now: datetime, log=print) -> dict | None:
    """Return a newer tagged city release, with its seven-day cool-down."""
    if not repo:
        return None
    try:
        response = await client.get(f"https://api.github.com/repos/{repo}/releases/latest")
        response.raise_for_status()
        data = response.json()
        tag = str(data.get("tag_name") or "")
        version = tag[1:] if tag.startswith("v") else tag
        candidate, installed = _numeric_version(version), _numeric_version(current_version)
        if candidate is None or installed is None or candidate <= installed:
            return None
        published = _when(data.get("published_at"))
        if published is None:
            return None
        return {"name": "Agentopolis", "version": version, "tag": tag, "published_at": published,
                "cooldown_ends": published + COOLDOWN}
    except Exception as exc:  # noqa: BLE001 - a GitHub outage must not fail the nightly run
        log(f"city release check failed for {repo}: {exc}")
        return None


async def check(images, records, daemon_version: str = "", log=print) -> list[dict]:
    """Compare every pin with upstream; save one row per tool."""
    pins: dict[str, tuple[str, list[str]]] = {}
    for img in images:
        for arg, version in img.pins.items():
            if arg in SOURCES:
                v, names = pins.get(arg, (version, []))
                pins[arg] = (v, names + [img.name])
    out = []
    async with httpx.AsyncClient(headers=UA, timeout=30, follow_redirects=True) as client:
        for arg, (installed, names) in sorted(pins.items()):
            tool, source, where, prefix = SOURCES[arg]
            try:
                version, at = await latest(client, source, where, prefix, daemon_version)
                ends = at + COOLDOWN if at else None
                await records.release_save(tool, ", ".join(names), installed, version, at, ends)
                row = {"tool": tool, "installed": installed, "latest": version, "latest_at": at,
                       "cooldown_ends": ends, "newer": newer(version, installed)}
                if row["newer"]:
                    log(f"release: {tool} {version} is out (installed {installed})"
                        + (f"; cool-down ends {ends:%Y-%m-%d}" if ends else ""))
            except Exception as exc:  # noqa: BLE001 - one source down must not stop the others
                await records.release_save(tool, ", ".join(names), installed, "", None, None,
                                           f"{type(exc).__name__}: {exc}")
                row = {"tool": tool, "installed": installed, "error": str(exc)}
                log(f"release check failed for {tool}: {exc}")
            out.append(row)
    return out
