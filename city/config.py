"""Settings from /srv/city/settings.toml, secrets from /run/secrets/*.

Instance values (domain, port, base path) live outside the repo. Every value
has a safe default, so the city starts with no settings file at all.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_SETTINGS_PATH = "/srv/city/settings.toml"
DEFAULT_SECRETS_DIR = "/run/secrets"


class ConfigError(Exception):
    pass


def normalize_base_path(value: str) -> str:
    """'/city/' -> '/city'. The base path must not be empty or '/'."""
    path = "/" + value.strip().strip("/")
    if path == "/":
        raise ConfigError("base_path must not be '/': the city lives under a sub-path such as /city")
    if any(c in path for c in " ?#"):
        raise ConfigError(f"invalid base_path: {value!r}")
    return path


@dataclass
class Settings:
    base_path: str = "/city"
    port: int = 3032
    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "city"
    db_user: str = "city"
    session_idle_hours: int = 12
    login_max_failures: int = 5
    login_lock_minutes: int = 15
    allow_paid_workers: bool = False
    max_running: int = 4
    git_hosts: list[str] = field(default_factory=lambda: ["github.com", "gitlab.com"])
    expected_ports: list[int] = field(default_factory=list)
    secrets_dir: str = DEFAULT_SECRETS_DIR
    # Phase 2: where projects and worker files live, and how job containers run.
    projects_dir: str = "/srv/city/projects"
    workers_dir: str = "/srv/city/workers"
    compose_project: str = "city"           # prefix of the Docker networks: city_egress, city_models
    git_image: str = "city-app:latest"      # image of the short-lived git containers
    job_memory_mb: int = 1200               # memory cap of each job container
    memory_reserve_mb: int = 500            # a job starts only if this much is left after its cap
    # Phase 4: the planner's ttyd socket, in the volume shared by planner and web.
    planner_socket: str = "/run/planner/ttyd.sock"
    # Phase 7: the security service's night (UTC), and what it may do alone.
    security_nightly_utc: str = "01:30"     # scan, backup, release check, then a patch run
    security_auto_patch: bool = True         # roll out rebuilt images at night
    security_keep_backups: int = 14
    security_require_report: bool = True     # postpone a rollout whose pre-flight report was not pushed

    def __post_init__(self) -> None:
        self.base_path = normalize_base_path(self.base_path)
        if not 1 <= int(self.port) <= 65535:
            raise ConfigError(f"invalid port: {self.port}")
        if not 0 <= int(self.max_running) <= 32:
            raise ConfigError(f"invalid max_running: {self.max_running}")
        self.git_hosts = [str(h).strip().lower() for h in self.git_hosts if str(h).strip()]
        hh, _, mm = str(self.security_nightly_utc).partition(":")
        if not (hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60):
            raise ConfigError(f"invalid security_nightly_utc (HH:MM): {self.security_nightly_utc!r}")
        if not 1 <= int(self.security_keep_backups) <= 365:
            raise ConfigError(f"invalid security_keep_backups: {self.security_keep_backups}")

    def secret(self, name: str) -> str:
        return read_secret(name, self.secrets_dir)

    def dsn(self) -> str:
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.db_host,
            port=self.db_port,
            dbname=self.db_name,
            user=self.db_user,
            password=self.secret("db_password"),
        )


def read_secret(name: str, secrets_dir: str = DEFAULT_SECRETS_DIR) -> str:
    if "/" in name or name.startswith("."):
        raise ConfigError(f"invalid secret name: {name!r}")
    path = Path(secrets_dir) / name
    try:
        value = path.read_text().strip()
    except OSError as exc:
        raise ConfigError(f"cannot read secret {name!r} from {path}: {exc.strerror}") from None
    if not value:
        raise ConfigError(f"secret {name!r} is empty")
    return value


_KNOWN = set(Settings.__dataclass_fields__)


def load_settings(path: str | None = None, **overrides) -> Settings:
    """Read settings.toml (path, $CITY_SETTINGS, or the default), then apply overrides."""
    path = path or os.environ.get("CITY_SETTINGS", DEFAULT_SETTINGS_PATH)
    data: dict = {}
    p = Path(path)
    if p.is_file():
        with p.open("rb") as f:
            raw = tomllib.load(f)
        # Accept both flat keys and a [city] table.
        data = {**raw.get("city", {}), **{k: v for k, v in raw.items() if not isinstance(v, dict)}}
    unknown = set(data) - _KNOWN
    data = {k: v for k, v in data.items() if k in _KNOWN}
    if os.environ.get("CITY_SECRETS_DIR"):
        data["secrets_dir"] = os.environ["CITY_SECRETS_DIR"]
    data.update({k: v for k, v in overrides.items() if v is not None})
    settings = Settings(**data)
    settings.unknown_keys = sorted(unknown)  # type: ignore[attr-defined]
    return settings
