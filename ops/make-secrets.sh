#!/bin/sh
# Run once as the city user: random secrets and a settings file, outside the repo.
# Existing files are kept. Secret files are 640 inside a 700 folder: group-readable
# so the containers' non-root users (group 0 under rootless Docker) can read them.
set -eu
CITY=/srv/city
APP="$(cd "$(dirname "$0")/.." && pwd)"
umask 077

mkdir -p "$CITY/secrets" && chmod 700 "$CITY/secrets"
for name in db_password session_key; do
  f="$CITY/secrets/$name"
  if [ -s "$f" ]; then
    echo "kept    $f"
  else
    python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$f"
    echo "created $f"
  fi
  chmod 640 "$f"
done

if [ -f "$CITY/settings.toml" ]; then
  echo "kept    $CITY/settings.toml"
else
  cp "$APP/settings.example.toml" "$CITY/settings.toml"
  echo "created $CITY/settings.toml (edit it there, never in the repo)"
fi
chmod 640 "$CITY/settings.toml"

ln -sf ../../ops/pre-push "$APP/.git/hooks/pre-push" 2>/dev/null && echo "installed the pre-push secret check" || true
