"""Settings from /srv/city/settings.toml, secrets from /run/secrets/*.

Instance values (domain, port, base path) live outside the repo. Every value
has a safe default, so the city starts with no settings file at all.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import get_args, get_origin, get_type_hints
from zoneinfo import ZoneInfo

DEFAULT_SETTINGS_PATH = "/srv/city/settings.toml"
DEFAULT_SECRETS_DIR = "/run/secrets"


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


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
    jobs_cleanup_days: int = 30
    jobs_archive_days: int = 90
    previews_keep_days: int = 2
    workers_dir: str = "/srv/city/workers"
    compose_project: str = "city"           # prefix of the Docker networks: city_egress, city_models
    git_image: str = "city-app:latest"      # image of the short-lived git containers
    git_credentials_dir: str = "/srv/city/secrets/git"   # saved git credentials (Settings, Git credentials)
    job_memory_mb: int = 1200               # memory cap of each job container
    memory_reserve_mb: int = 500            # a job starts only if this much is left after its cap
    # Phase 4: the planner's ttyd socket, in the volume shared by planner and web.
    planner_socket: str = "/run/planner/ttyd.sock"
    # Phase 7: the security service's night (UTC), and what it may do alone.
    security_nightly_utc: str = "03:30"     # scan, backup, release check, then a patch run
    security_auto_patch: bool = True         # roll out rebuilt images at night
    security_keep_backups: int = 3
    security_keep_weekly_backups: int = 2
    security_keep_monthly_backups: int = 1
    security_require_report: bool = True     # postpone a rollout whose pre-flight report was not pushed
    city_update_repo: str = ""
    city_update_mode: str = "notify"
    city_self_project: str = ""          # the city's own project: its main is deployed nightly (self-deploy)
    city_publish_after_hours: int = 24   # then pushed to its remote's default branch after this long without problems
    display_timezone: str = "UTC"        # zone of the dates shown on the website; schedules stay in UTC
    # Phase 8: the tester. public_url is the city's address on the internet
    # (https://example.com/city/); empty, the checks of the public site are skipped.
    public_url: str = ""
    tests_enabled: bool = True               # false: no scheduled test (buttons still work)
    tester_health_minutes: int = 15
    tester_website_hours: int = 6
    tester_passive_utc: str = "08:00"        # ZAP baseline of the live site, daily
    tester_weekly_day: str = "sun"           # attack scan, crash drills, restore test, code review
    tester_attack_utc: str = "06:00"
    tester_drills_utc: str = "07:00"
    tester_restore_utc: str = "08:30"
    tester_review_utc: str = "09:00"
    tester_drills: bool = True               # the weekly crash drills (they also stop after a failed recovery)
    # Phase 9: previews of each job's version of a site, built in short-lived containers.
    previews_dir: str = "/srv/city/previews"
    preview_image: str = "city-preview:latest"
    preview_memory_mb: int = 2048
    preview_minutes: int = 20
    incident_minutes: int = 1                # a service down this long: banner and incident report
    # 0.9.6: dependencies installed once per lockfile and shared read-only; each job built when it reaches review.
    deps_dir: str = "/srv/city/cache/deps"
    deps_keep: int = 2                       # installs kept per project (each can be hundreds of MB)
    build_on_review: bool = True             # a job with commits gets a build check (its preview) in review
    # 0.9.6: automatic reviews. The dispatcher starts a headless planner run (Claude Pro limits) when jobs
    # reach review and the admin's planner session is idle.
    planner_auto_review: bool = True
    planner_review_minutes: int = 30         # at least this long between two runs
    planner_reviews_per_day: int = 16        # at most this many runs in 24 hours
    planner_idle_minutes: int = 10           # the admin's planner session must be this quiet
    planner_review_timeout_minutes: int = 40
    # 0.9.7: automatic reviews run in a short-lived container from the planner image, without the planner's
    # access to the city: the planner's home volume (its Claude login), the projects and the planner token only.
    planner_image: str = "city-planner:latest"
    planner_token_file: str = "/srv/city/secrets/planner_token"    # a host path: the daemon mounts it
    # 0.9.13: automatic issue runs. The repo owner's open GitHub issues become planner runs that file jobs.
    issues_repo: str = ""                    # owner/name on github.com; empty: off
    issues_project: str = ""                 # the city project the jobs go to
    issues_check_minutes: int = 60           # how often the dispatcher asks GitHub
    issues_per_run: int = 5                  # at most this many issues in one planner run
    ideas_max_open: int = 7                  # no new daily idea while this many ideas wait, city-wide
    # Disk management: Docker build cache cap and minimum free space before a patch run builds.
    docker_build_cache_gb: int = 4           # GB of build cache kept after a patch run or watchdog cleanup
    patch_min_free_gb: int = 10              # GB of free disk required before building; cleanup first if below

    def __post_init__(self) -> None:
        self.base_path = normalize_base_path(self.base_path)
        if not 1 <= int(self.port) <= 65535:
            raise ConfigError(f"invalid port: {self.port}")
        if not 0 <= int(self.max_running) <= 32:
            raise ConfigError(f"invalid max_running: {self.max_running}")
        for key, low, high in (("jobs_cleanup_days", 0, 3650), ("jobs_archive_days", 1, 3650),
                               ("previews_keep_days", 0, 3650)):
            if not low <= int(getattr(self, key)) <= high:
                raise ConfigError(f"invalid {key} ({low} to {high}): {getattr(self, key)!r}")
        self.git_hosts = [str(h).strip().lower() for h in self.git_hosts if str(h).strip()]
        try:
            ZoneInfo(self.display_timezone)
        except (KeyError, ValueError, OSError, TypeError):         # ZoneInfoNotFoundError is a KeyError
            raise ConfigError(f"unknown display_timezone (like Europe/Paris): {self.display_timezone!r}") from None
        if not 1 <= int(self.city_publish_after_hours) <= 168:
            raise ConfigError("invalid city_publish_after_hours (1-168): " + repr(self.city_publish_after_hours))
        if self.city_self_project and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", self.city_self_project):
            raise ConfigError("invalid city_self_project (a project name): " + repr(self.city_self_project))
        if self.city_update_mode not in ("notify", "auto"):
            raise ConfigError("invalid city_update_mode (notify or auto): " + repr(self.city_update_mode))
        if self.city_update_repo != "" and not re.fullmatch(r"[\w.-]+/[\w.-]+", self.city_update_repo):
            raise ConfigError("invalid city_update_repo (owner/repo): " + repr(self.city_update_repo))
        hh, _, mm = str(self.security_nightly_utc).partition(":")
        if not (hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60):
            raise ConfigError(f"invalid security_nightly_utc (HH:MM): {self.security_nightly_utc!r}")
        if not 1 <= int(self.security_keep_backups) <= 365:
            raise ConfigError(f"invalid security_keep_backups: {self.security_keep_backups}")
        if not 0 <= int(self.security_keep_weekly_backups) <= 52:
            raise ConfigError(f"invalid security_keep_weekly_backups: {self.security_keep_weekly_backups}")
        if not 0 <= int(self.security_keep_monthly_backups) <= 24:
            raise ConfigError(f"invalid security_keep_monthly_backups: {self.security_keep_monthly_backups}")
        for key in ("tester_passive_utc", "tester_attack_utc", "tester_drills_utc", "tester_restore_utc",
                    "tester_review_utc"):
            hh, _, mm = str(getattr(self, key)).partition(":")
            if not (hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60):
                raise ConfigError(f"invalid {key} (HH:MM): {getattr(self, key)!r}")
        self.tester_weekly_day = str(self.tester_weekly_day).strip().lower()[:3]
        if self.tester_weekly_day not in WEEKDAYS:
            raise ConfigError(f"invalid tester_weekly_day (mon..sun): {self.tester_weekly_day!r}")
        if not 5 <= int(self.tester_health_minutes) <= 1440:
            raise ConfigError(f"invalid tester_health_minutes: {self.tester_health_minutes}")
        if not 1 <= int(self.tester_website_hours) <= 168:
            raise ConfigError(f"invalid tester_website_hours: {self.tester_website_hours}")
        self.public_url = str(self.public_url).strip()
        if self.public_url:
            if not self.public_url.startswith("https://") or any(c in self.public_url for c in " ?#"):
                raise ConfigError(f"invalid public_url (https://example.com/city/): {self.public_url!r}")
            if not self.public_url.endswith("/"):
                self.public_url += "/"
        if not 512 <= int(self.preview_memory_mb) <= 8192:
            raise ConfigError(f"invalid preview_memory_mb: {self.preview_memory_mb}")
        if not 1 <= int(self.preview_minutes) <= 120:
            raise ConfigError(f"invalid preview_minutes: {self.preview_minutes}")
        if not 1 <= int(self.incident_minutes) <= 60:
            raise ConfigError(f"invalid incident_minutes: {self.incident_minutes}")
        for key, low, high in (("deps_keep", 1, 20), ("planner_review_minutes", 5, 1440),
                               ("planner_reviews_per_day", 1, 200), ("planner_idle_minutes", 0, 240),
                               ("planner_review_timeout_minutes", 5, 180), ("issues_check_minutes", 15, 1440),
                               ("issues_per_run", 1, 20), ("ideas_max_open", 1, 50), ("docker_build_cache_gb", 1, 100),
                               ("patch_min_free_gb", 1, 200)):
            if not low <= int(getattr(self, key)) <= high:
                raise ConfigError(f"invalid {key} ({low} to {high}): {getattr(self, key)!r}")
        self.issues_repo, self.issues_project = str(self.issues_repo).strip(), str(self.issues_project).strip()
        if self.issues_repo:
            from city.issues import valid_repo
            if not valid_repo(self.issues_repo):
                raise ConfigError(f"invalid issues_repo (owner/name on github.com): {self.issues_repo!r}")
        self.expected_ports = sorted({int(p) for p in self.expected_ports if 0 < int(p) < 65536})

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

# Settings an administrator may change through the web UI. Keep this explicit:
# security controls, login/session policy, self-update, issue source, git hosts,
# ports, tester settings, paid work, credentials, and deployment addresses stay
# in settings.toml.
EDITABLE = frozenset({
    "max_running", "jobs_cleanup_days",
    "jobs_archive_days", "previews_keep_days", "job_memory_mb", "memory_reserve_mb",
    "preview_memory_mb", "preview_minutes",
    "incident_minutes", "deps_keep", "build_on_review", "planner_auto_review",
    "planner_review_minutes", "planner_reviews_per_day", "planner_idle_minutes",
    "planner_review_timeout_minutes", "issues_project", "issues_check_minutes", "issues_per_run", "ideas_max_open",
    "display_timezone",
})

SETTING_HELP: dict[str, str] = {
    "max_running": "Job containers running at once, across all workers (0 to 32).",
    "jobs_cleanup_days": "Finished jobs are kept this many days before cleanup (0 disables deletion; 0 to 3650).",
    "jobs_archive_days": "Archive JSONL entries are kept this many days (1 to 3650).",
    "previews_keep_days": "Built previews are kept this many days after accepted, cancelled, failed or split jobs (0 disables expiry; 0 to 3650).",
    "job_memory_mb": "Memory cap for each job container, in MB.",
    "memory_reserve_mb": "Free VM memory required after the job memory cap, in MB.",
    "preview_memory_mb": "Memory cap of a preview build, in MB (512 to 8192); builds count toward max_running.",
    "preview_minutes": "A preview build stops after this many minutes (1 to 120).",
    "incident_minutes": "A service-down or worker-error incident is reported after this many minutes (1 to 60).",
    "deps_keep": "Dependency installs kept per project (1 to 20).",
    "build_on_review": "Build each job's commits when it reaches review as its build check.",
    "planner_auto_review": "Start a headless planner run automatically when jobs reach review.",
    "planner_review_minutes": "Minimum minutes between automatic reviews (5 to 1440).",
    "planner_reviews_per_day": "Maximum automatic reviews in 24 hours (1 to 200).",
    "planner_idle_minutes": "Minutes your planner session must be quiet before an automatic review (0 to 240).",
    "planner_review_timeout_minutes": "An automatic review stops after this many minutes (5 to 180).",
    "issues_project": "City project where issue runs file their jobs.",
    "issues_check_minutes": "How often the dispatcher reads issues, in minutes (15 to 1440).",
    "issues_per_run": "Maximum issues in one issue run (1 to 20).",
    "display_timezone": "Time zone of the dates shown on the website, for example Europe/Paris. Schedules stay in UTC.",
    "ideas_max_open": "No new daily idea while this many ideas are waiting, all projects together (1 to 50).",
}


def apply_overrides(settings: Settings, rows) -> Settings:
    """Apply validated database values for explicitly web-editable settings."""
    hints = get_type_hints(Settings)
    values = {}
    for row in rows:
        key, value = row["key"], row["value"]
        if key not in EDITABLE:
            continue
        expected = hints[key]
        if expected in (str, int, bool, float):
            valid = type(value) is expected
        elif get_origin(expected) is list:
            item_type = get_args(expected)[0]
            valid = isinstance(value, list) and all(type(item) is item_type for item in value)
        else:
            valid = isinstance(value, expected)
        if not valid:
            raise ConfigError(f"invalid type for setting override {key!r}")
        values[key] = value
    updated = Settings(**{**{f.name: getattr(settings, f.name) for f in fields(Settings)}, **values})
    if hasattr(settings, "unknown_keys"):
        updated.unknown_keys = settings.unknown_keys  # type: ignore[attr-defined]
    return updated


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
