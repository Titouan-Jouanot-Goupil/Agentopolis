"""Report secret-like paths readable from this container; never expose values."""

import argparse
import json
import os
from pathlib import Path
import re


# Paths and mounts below are grounded in compose.yaml (service mounts and secrets),
# city/config.py (DEFAULT_SECRETS_DIR and settings path),
# city/projects/credentials.py (git credential JSON files), and the image Dockerfiles
# for planner and Codex worker login locations.
KNOWN_FILES = {
    "/run/secrets/db_password": "db_password (compose.yaml)",
    "/run/secrets/session_key": "session_key (compose.yaml)",
    "/run/secrets/planner_token": "planner_token (compose.yaml)",
    "/run/secrets/city_push_key": "city_push_key (compose.yaml)",
    "/srv/city/settings.toml": "settings.toml (compose.yaml; city/config.py)",
    "/home/planner/.claude/.credentials.json": "planner Claude login (compose.yaml; images/planner/Dockerfile)",
    "/home/planner/.claude/settings.json": "planner Claude settings (compose.yaml; images/planner/Dockerfile)",
    "/login/auth.json": "worker Codex login (images/worker-codex/Dockerfile)",
    "/login/config.toml": "worker Codex settings (images/worker-codex/Dockerfile)",
    "/var/run/docker.sock": "Docker socket (compose.yaml)",
}
SECRET_DIRS = {
    "/srv/city/secrets": "secrets directory (compose.yaml)",
    "/srv/city/secrets/git": "git credentials directory (compose.yaml; city/projects/credentials.py)",
}
SECRET_ENV = re.compile(r"TOKEN|KEY|SECRET|PASSWORD", re.IGNORECASE)
# The official Python images set GPG_KEY to the fingerprint of the person who signs Python's releases:
# a public name for a public key. Only something of that exact shape is left out.
PUBLIC_ENV = {"GPG_KEY": re.compile(r"[0-9A-F]{40}")}


def probe(where, root="/"):
    """Return readable secret locations, using only a one-byte file probe."""
    base = Path(root)

    def rooted(path):
        return base / path.lstrip("/")

    readable = []
    seen = set()

    def add(kind, path):
        key = (kind, path)
        if key not in seen:
            seen.add(key)
            readable.append({"kind": kind, "path": path})

    for path, kind in KNOWN_FILES.items():
        candidate = rooted(path)
        if path == "/var/run/docker.sock":
            try:
                if candidate.exists() and os.access(candidate, os.R_OK | os.W_OK):
                    add(kind, path)
            except OSError:
                pass
            continue
        try:
            with candidate.open("rb") as secret_file:
                secret_file.read(1)  # discard; content is never retained or emitted
            add(kind, path)
        except OSError:
            pass

    # Enumerate names only. This catches project credentials and additional
    # Compose secrets without opening files except for the one-byte probe.
    for directory, label in SECRET_DIRS.items():
        try:
            entries = sorted(rooted(directory).iterdir())
        except OSError:
            continue
        for candidate in entries:
            if not candidate.is_file():
                continue
            try:
                with candidate.open("rb") as secret_file:
                    secret_file.read(1)
                path = "/" + str(candidate.relative_to(base)).replace(os.sep, "/")
                add(label, path)
            except OSError:
                pass

    for name, value in os.environ.items():
        if SECRET_ENV.search(name) and not (name in PUBLIC_ENV and PUBLIC_ENV[name].fullmatch(value)):
            add("environment variable name (value not inspected)", "env:" + name)
    docker_host = os.environ.get("DOCKER_HOST")
    if docker_host:
        add("Docker host environment (value not reported)", "env:DOCKER_HOST")

    return {"where": where, "readable": readable}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--where", required=True, help="container or execution location label")
    parser.add_argument("--root", default="/", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    print(json.dumps(probe(args.where, args.root), sort_keys=True))


if __name__ == "__main__":
    main()
