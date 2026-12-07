---
name: city-settings-files
description: "How to add, change or remove a setting, an environment value or a secret in the Agentopolis repo (/srv/city/app): city/config.py, settings.example.toml, the git-ignored .env, ops/make-secrets.sh and compose secrets. Use it whenever a change here reads a new config value, renames or drops one, edits settings.example.toml or .env, adds a secret, or someone asks to \"make X configurable\", even for a one-line default. In this repo it replaces the general env-files skill."
---

# Agentopolis settings, env and secrets

The city must start with no settings file at all, every value an admin may change must be easy to find and short to read, and nothing secret may reach the public repo. Each kind of value has its place:

| Kind | Where | Who writes it |
|---|---|---|
| Every setting, its safe default, its range check | `Settings` in `city/config.py` | the code |
| The instance's values | `/srv/city/settings.toml` (never in the repo) | the admin, or the planner (in place: it is a mounted file) |
| Every setting an admin may want to change, with its default | `settings.example.toml` (committed) | the code's author |
| What each setting means, at length | README-LARGE.md, Configuration table | the code's author |
| Values compose interpolates (`CITY_PORT`) | `/srv/city/app/.env` (git-ignored; no `.env.example` exists) | the admin |
| Passwords, tokens, keys | `/srv/city/secrets/<name>` (640), made by `ops/make-secrets.sh`, mounted through compose `secrets:` | the setup script |

Internal keys (`db_*`, `port`, `secrets_dir`, image names, `compose_project`, `planner_token_file`) may stay out of the example, but never out of README-LARGE's table.

## Add a setting (all in one change)

1. **`city/config.py`:** a field with a safe default. Check numbers and formats in `__post_init__`, raising a `ConfigError` that names the key and the allowed range. A wrong value must stop the city at start with a clear message, not misbehave at night.
2. **Read it as `settings.<key>`** (the web: `request.app.state.settings`; the dispatcher: `self.settings`). Never read city settings from `os.environ`. A container without `settings.toml` gets the value from the service that has it (an environment variable in its `RunSpec`, or the planner API), not a mount of the file.
3. **`settings.example.toml`:** `key = <default>`, under the group it belongs to, with a comment of 2 lines at most: what it does, the unit, and the range when it isn't obvious. The admin scans this file for the knob they need, and long comments hide the keys. Anything longer goes to README-LARGE.
4. **README-LARGE.md, Configuration:** ``| `key` | default | meaning (range) |``. `tests/test_docs.py` fails without it.
5. **A test** of the default and of a refused value (as in `tests/test_config.py`).
6. **Say what an admin must do:** a changed `settings.toml` takes effect once the services that read it are recreated (`docker compose up -d --force-recreate web dispatcher`).

Good:
```toml
# Automatic reviews: at least this long between two runs (minutes, 5 to 1440)
planner_review_minutes = 30
```
Too long: five lines on how reviews work, alternatives and history above one key. Move them to README-LARGE.

## Rename or remove a setting

- Remove it from all three places. `tests/test_docs.py` fails when the example names a key the city no longer reads.
- Instance files keep the old key: `load_settings` ignores unknown keys and lists them in `settings.unknown_keys`. Say in the commit and in README-LARGE that admins may delete it.

## Add a secret

- `ops/make-secrets.sh`: create it when missing (random, or empty when it comes from outside), keep an existing one, `chmod 640`. The folder is 700; 640 lets the containers' non-root users read it through group 0.
- `compose.yaml`: a `secrets:` entry with a file under `/srv/city/secrets/`, given only to the services that need it. `tests/test_city_access.py` checks the path.
- README-LARGE: add it to the secrets row of the `/srv/city` folder table.
- Read it with `settings.secret("<name>")`.
- Never commit a value, not even a realistic-looking fake: build test strings at run time (`"-----BEGIN " + "OPENSSH PRIVATE KEY-----"`), or the pre-push scan stops the push.

## Check

`.venv/bin/python -m pytest -q tests/test_config.py tests/test_docs.py tests/test_city_access.py`
