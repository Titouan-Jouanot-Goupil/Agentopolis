#!/bin/sh
# Run once as the city user (machinectl shell city@), and again after an update:
# random secrets (database, sessions, the planner's API token), the planner's
# copy of the city's push key, the settings
# file, the city's folders, the example worker files, and the Docker socket's
# group. Existing files are kept.
# Secret files are 640 inside a 700 folder: group-readable so the containers'
# non-root users (group 0 under rootless Docker) can read them.
set -eu
CITY=/srv/city
APP="$(cd "$(dirname "$0")/.." && pwd)"
umask 077

mkdir -p "$CITY/secrets" && chmod 700 "$CITY/secrets"
for name in db_password session_key planner_token; do
  f="$CITY/secrets/$name"
  if [ -s "$f" ]; then
    echo "kept    $f"
  else
    python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$f"
    echo "created $f"
  fi
  chmod 640 "$f"
done

# The key the planner pushes the city's repo with: the SSH deploy key with write
# access made in PLAN.md (~/.ssh/city_code). Empty: the planner cannot push.
f="$CITY/secrets/city_push_key"
if [ -s "$f" ]; then
  echo "kept    $f"
elif [ -f "$HOME/.ssh/city_code" ]; then
  cp "$HOME/.ssh/city_code" "$f"
  echo "created $f (a copy of ~/.ssh/city_code)"
else
  : > "$f"
  echo "created $f (empty: the planner cannot push the city's repo)"
fi
chmod 640 "$f"

if [ -f "$CITY/settings.toml" ]; then
  echo "kept    $CITY/settings.toml"
else
  cp "$APP/settings.example.toml" "$CITY/settings.toml"
  echo "created $CITY/settings.toml (edit it there, never in the repo)"
fi
# Group-writable: the planner (group 0 inside = the city group) may change the city's settings.
chmod 660 "$CITY/settings.toml"

# Projects: written by the dispatcher and the job containers (user 10001, group 0
# inside = the city group outside), so the folder is group-writable.
mkdir -p "$CITY/projects" && chmod 770 "$CITY/projects"
# Worker files: read by the dispatcher and written by the Workers page (both
# user 10001, group 0 inside = the city group outside), so group-writable.
mkdir -p "$CITY/workers" && chmod 770 "$CITY/workers"
if [ -z "$(ls -A "$CITY/workers")" ]; then
  for f in "$APP"/ops/workers/*.toml; do
    install -m 660 "$f" "$CITY/workers/"
    echo "created $CITY/workers/$(basename "$f")"
  done
else
  echo "kept    $CITY/workers/ (not empty)"
fi
# Files the city user owns become group-writable too, so the website can edit them.
find "$CITY/workers" -maxdepth 1 -name '*.toml' -user "$(id -u)" -exec chmod 660 {} +
# The security service (user 10001, group 0 inside): its clean clone for builds,
# the throwaway stack's secrets and the VM snapshot in security/, database dumps
# in backups/. (Its report requests go to /srv/city/status/requests, made by
# ops/status.py init.)
mkdir -p "$CITY/security" "$CITY/backups" && chmod 2770 "$CITY/security" "$CITY/backups"
# The tester (the same user): its clean clones and the throwaway copy's secrets.
mkdir -p "$CITY/tester/layout" && chmod 2770 "$CITY/tester" "$CITY/tester/layout"   # layout: the screenshots, shown by the website
# Full stop: the wake time written by the security service, read by ops/wake.py
# (the city user's timer), which leaves its heartbeat there for the website.
mkdir -p "$CITY/wake" && chmod 2775 "$CITY/wake"
# Built previews of jobs: written by the dispatcher, read by the website.
mkdir -p "$CITY/previews" && chmod 2770 "$CITY/previews"
# Shared dependency installs (node_modules, one per lockfile): written by the dispatcher.
mkdir -p "$CITY/cache/deps" && chmod 2770 "$CITY/cache" "$CITY/cache/deps"
# Saved git credentials (Settings, Git credentials): written by the website, files 640.
mkdir -p "$CITY/secrets/git" && chmod 2770 "$CITY/secrets/git"

# The rootless Docker socket must belong to the city's own group, which is group 0
# inside containers: the dispatcher (user 10001, group 0) can then use it. By
# default dockerd gives it the host's "docker" group when one exists.
CONF="$HOME/.config/docker/daemon.json"
mkdir -p "$(dirname "$CONF")"
python3 - "$CONF" <<'PY'
import json, sys
path = sys.argv[1]
try:
    with open(path) as f:
        conf = json.load(f)
except FileNotFoundError:
    conf = {}
if conf.get("group") != "0":
    conf["group"] = "0"
    with open(path, "w") as f:
        json.dump(conf, f, indent=2)
        f.write("\n")
    print(f"updated {path}: socket group 0 (applies at the next Docker start)")
else:
    print(f"kept    {path}")
PY
SOCK="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/docker.sock"
if [ -S "$SOCK" ]; then
  chgrp "$(id -g)" "$SOCK" && echo "set     the group of $SOCK (until Docker restarts)"
fi

ln -sf ../../ops/pre-push "$APP/.git/hooks/pre-push" 2>/dev/null && echo "installed the pre-push secret check" || true
