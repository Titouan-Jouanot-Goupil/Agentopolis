"""The city's images: which compose service builds each one, which services run
it, its Dockerfile's base images and pinned tool versions, and how to check a
new build of it before it replaces the running one.

The catalog comes from `docker compose config --format json`, so compose.yaml
stays the one place that says what the city runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# The order in which a patch run replaces services: the database first, the
# security service itself last (a helper container replaces it).
ROLLOUT_ORDER = ["db", "web", "dispatcher", "ollama", "planner", "tester", "security"]
SELF = "security"

# Commands that must succeed in a new image that no throwaway stack covers.
# city-app and city-db are checked on the throwaway stack (canary.yaml) instead.
TOOL_CHECKS: dict[str, list[list[str]]] = {
    "city-planner": [["claude", "--version"], ["ttyd", "--version"],
                     ["python", "-c", "import city.planner.__main__, city.planner.review, city.planner.usage, city.audits, city.mcp.server"]],
    "city-ollama": [["ollama", "--version"]],
    "city-worker-aider": [["/opt/aider/bin/aider", "--version"], ["python3", "-c", "import city.adapters.aider"]],
    "city-worker-codex": [["codex", "--version"], ["python3", "-c", "import city.adapters.codex"]],
    "city-worker-claude": [["claude", "--version"], ["python3", "-c", "import city.adapters.claude"]],
    "city-worker-grok": [["grok", "--version"], ["python3", "-c", "import city.adapters.grok"]],
    "city-worker-kiro": [["kiro-cli", "--version"], ["python3", "-c", "import city.adapters.kiro"]],
    "city-worker-copilot": [["copilot", "--version"], ["python3", "-c", "import city.adapters.copilot"]],
    "city-worker-antigravity": [["antigravity", "--version"], ["python3", "-c", "import city.adapters.antigravity"]],
    "city-security": [["trivy", "--version"], ["docker", "--version"], ["docker", "compose", "version"],
                      ["docker", "buildx", "version"], ["city-security", "--help"], ["city-tester", "--help"],
                      ["python", "-c", "import city.security.service, city.tester.service, city.tester.drills"]],
    "city-preview": [["node", "--version"], ["npm", "--version"], ["corepack", "--version"]],
    "city-scanner-testssl": [["testssl.sh", "--version"]],
    "city-scanner-zap": [["java", "-version"], ["test", "-x", "/zap/zap-baseline.py"]],
    "city-scanner-layout": [["python", "-c", "import playwright.sync_api"]],
    "city-scanner-nuclei": [["nuclei", "-version"], ["test", "-d", "/opt/nuclei-templates/http"]],
}
CANARY_IMAGES = ("city-app", "city-db")
# Compose profiles of images that are built but never run as services: the
# dispatcher starts worker containers, the tester starts scanner containers.
BUILD_PROFILES = ("workers", "scanners")


def profile_args() -> list[str]:
    return [arg for p in BUILD_PROFILES for arg in ("--profile", p)]

PIN_RE = re.compile(r"^\s*ARG\s+([A-Z][A-Z0-9_]*_VERSION)=(\S+)\s*$", re.M)
ARG_RE = re.compile(r"^\s*ARG\s+([A-Za-z_][A-Za-z0-9_]*)(?:=(\S*))?\s*$")
FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?\s*$", re.I)


@dataclass
class CityImage:
    name: str                      # city-app
    services: list[str]            # compose services that run it: web, dispatcher
    build_service: str             # the compose service that builds it: web
    dockerfile: Path
    profiles: list[str] = field(default_factory=list)
    base: str = ""                 # the final stage's external base: python:3.13-slim
    bases: list[str] = field(default_factory=list)   # every external FROM
    pins: dict[str, str] = field(default_factory=dict)

    @property
    def tag(self) -> str:
        return f"{self.name}:latest"

    @property
    def component(self) -> str:
        return f"image:{self.name}"

    def tagged(self, tag: str) -> str:
        return f"{self.name}:{tag}"


def _substitute(value: str, args: dict[str, str]) -> str:
    return re.sub(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", lambda m: args.get(m[1], m[0]), value)


def parse_dockerfile(text: str) -> tuple[str, list[str], dict[str, str]]:
    """(final external base, every external base, pinned *_VERSION args)."""
    args: dict[str, str] = {}
    stages: dict[str, str] = {}            # stage alias -> its external base
    bases: list[str] = []
    final = ""
    seen_from = False
    for line in text.splitlines():
        m = ARG_RE.match(line)
        if m and not seen_from and m[2] is not None:
            args[m[1]] = m[2]              # a global ARG: usable in FROM
            continue
        m = FROM_RE.match(line)
        if not m:
            continue
        seen_from = True
        ref = _substitute(m[1], args)
        external = stages.get(ref.lower(), ref)
        if ref.lower() not in stages and ref != "scratch" and ref not in bases:
            bases.append(ref)
        if m[2]:
            stages[m[2].lower()] = external
        final = external
    return final, bases, dict(PIN_RE.findall(text))


def catalog(config: dict) -> list[CityImage]:
    """The images compose.yaml builds, from `docker compose config --format json`
    (absolute paths). A service with an image but no build (dispatcher) is added
    to its builder's services; services in a profile (workers) run no container."""
    services = config.get("services") or {}
    images: dict[str, CityImage] = {}
    users: dict[str, list[str]] = {}
    for svc, spec in services.items():
        image = str(spec.get("image") or "")
        name = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
        if not name:
            continue
        if not spec.get("profiles"):
            users.setdefault(name, []).append(svc)
        build = spec.get("build")
        if not build:
            continue
        context = Path(build.get("context") or ".")
        dockerfile = Path(build.get("dockerfile") or "Dockerfile")
        path = dockerfile if dockerfile.is_absolute() else context / dockerfile
        images[name] = CityImage(name=name, services=[], build_service=svc, dockerfile=path,
                                 profiles=list(spec.get("profiles") or []))
    for name, img in images.items():
        img.services = sorted(users.get(name, []), key=lambda s: ROLLOUT_ORDER.index(s)
                              if s in ROLLOUT_ORDER else len(ROLLOUT_ORDER))
        try:
            img.base, img.bases, img.pins = parse_dockerfile(img.dockerfile.read_text())
        except OSError:
            pass
    return sorted(images.values(), key=rollout_rank)


def rollout_rank(img: CityImage) -> float:
    if SELF in img.services:
        return len(ROLLOUT_ORDER)          # the security service replaces itself last (the tester shares its image)
    ranks = [ROLLOUT_ORDER.index(s) for s in img.services if s in ROLLOUT_ORDER]
    return min(ranks) if ranks else ROLLOUT_ORDER.index(SELF) - 0.5     # worker images: before security


def outdated_base(image_layers: list[str], base_layers: list[str]) -> bool:
    """True when the image was not built on the base's current layers."""
    return not base_layers or image_layers[:len(base_layers)] != base_layers
