# Agentopolis: full documentation

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel. One Claude planner writes the jobs and reviews the results. Everything is driven from one website. The only paid service is an existing Claude Pro subscription: workers use official CLIs and free API tiers, and a worker that could cost money stays locked.

The complete design is in [PLAN.md](PLAN.md). The city is built in ten phases (PLAN.md, "Build roadmap"). This file describes what exists today.

## Status

| Phase | What | State |
|---|---|---|
| 1 | VM setup script, `compose.yaml` with `db` and `web`, admin CLI, login page, status reporter, nginx location | Built |
| 2 to 10 | Dispatcher and workers, Workers page, planner, leases and quotas, handoffs, security service, tester, city map, first project | Not started |

## Technologies

| Category | Technology | Why |
|---|---|---|
| Language | Python 3.13 | One language for the whole city |
| Web | FastAPI, Uvicorn, Jinja templates, htmx (vendored, 2.0.4) | Server-rendered pages, no build step |
| Database | PostgreSQL 18 (official image), psycopg 3 async pool | Later also the only channel between agents |
| Passwords | argon2-cffi (Argon2id) | Only hashes are stored |
| Runtime | Docker Engine with Compose, rootless, as the `city` user | No container gets more rights than `city` |
| Front door | nginx with SSL | The only way in; the city listens on `127.0.0.1:3032` |
| Status reporter | Python standard library and git | Works even when Docker and the database are down |

## Repository layout

```
pyproject.toml          package "city"; console script `city`
Dockerfile              python:3.13-slim, non-root user 10001 (group 0), for web (and dispatcher later)
compose.yaml            db + web, hardened (read-only, no capabilities, no-new-privileges, memory limits)
settings.example.toml   copied once to /srv/city/settings.toml
city/
  cli.py                city web | health | migrate | admin create|list|reset-password|delete
  config.py             settings.toml + /run/secrets/*
  store.py              storage interface used by the web app and the CLI
  db.py                 async pool, numbered migrations (city/migrations/NNN_*.sql), PgStore
  auth/                 passwords.py, sessions.py, throttle.py, csrf.py
  web/                  app.py (mounted at base_path), routes/{login,health}.py, templates/, static/
ops/
  install-host.sh       root, once: the host setup (see below)
  make-secrets.sh       as city: secrets and settings.toml
  status.py             the status reporter
  secretscan.py         secret patterns shared by status.py and pre-push
  pre-push              git hook that refuses secrets and instance files
  systemd/              boot/shutdown report unit, heartbeat service and timer
  nginx/city.location.conf
tests/                  pytest
```

## The `/srv/city` folder

Everything the city writes lives under `/srv/city`; only `app/` is in this repo.

| Path | What | Mode |
|---|---|---|
| `/srv/city/app` | This repo | |
| `/srv/city/settings.toml` | Instance settings (base path, limits) | 640 |
| `/srv/city/secrets/` | `db_password`, `session_key`, `status_deploy_key` | folder 700, files 640 (key 600) |
| `/srv/city/status/` | Local clone of the private status repo; reports queue here | |
| `/srv/city/home/` | HOME of `city`, including rootless Docker's data | |

Secret files are group-readable (640) inside a 700 folder because rootless Docker mounts them as owned by root inside the container; the city's container users are in group 0, so they can read them without running as root. No other user on the VM can enter the folder.

## Starting your own city

### 1. Host setup (as root, once)

```bash
git clone https://github.com/Titouan-Jouanot-Goupil/Agentopolis.git /srv/city/app
/srv/city/app/ops/install-host.sh [--disable-root-docker] [--no-auto-reboot] [--no-swap]
```

The script can be run again safely. It:

1. Installs Docker Engine, Compose and the rootless extras from Docker's apt repository. The root daemon is left running unless you pass `--disable-root-docker`.
2. Creates the normal user `city` with `HOME=/srv/city/home` and gives it `/srv/city` (mode 700), with subordinate UID ranges.
3. Delegates CPU, memory, IO and process limits to user services, so container limits work rootless.
4. Turns on lingering for `city`, so its Docker starts at boot without a login.
5. Installs and enables rootless Docker for `city`, and sets `XDG_RUNTIME_DIR` and `DOCKER_HOST` in its `.profile`.
6. Turns on `unattended-upgrades` for Debian security and Docker updates, with `needrestart` and a reboot at 04:30 when needed (`--no-auto-reboot` turns the reboot off, for VMs shared with other projects).
7. Adds a 4 GB swap file if there is no swap.
8. Installs the status reporter's systemd units: a report at boot, one before shutdown, and a heartbeat every 6 hours.

### 2. Start the city (as `city`)

Open a real login session (`machinectl shell city@`; a plain `sudo -u city` does not start the user's systemd).

```bash
cd /srv/city/app
./ops/make-secrets.sh
./ops/status.py init git@github.com:<you>/<city-name>-status.git
#   add the printed public key to the private repo: Settings, Deploy keys, Allow write access
./ops/status.py test
docker compose up -d --build
docker compose ps                      # db and web: running (healthy)
```

To use another host port than 3032, put `CITY_PORT=<port>` in `/srv/city/app/.env` (git-ignored) and in your nginx `proxy_pass`.

### 3. nginx and the first admin

Copy the block from `ops/nginx/city.location.conf` into your existing `server { listen 443 ssl; server_name example.com; }` block, then as root:

```bash
nginx -t && systemctl reload nginx
```

As `city`:

```bash
docker compose exec web city admin create <your-name> --generate   # prints a 32-character password once
```

Open `https://example.com/city/` (with your domain) and sign in.

## Configuration

`/srv/city/settings.toml` (all keys optional; see `settings.example.toml`):

| Key | Default | Meaning |
|---|---|---|
| `base_path` | `/city` | Every page, route, asset and cookie lives under it; `/city` redirects to `/city/` |
| `session_idle_hours` | 12 | Sessions end after this long without activity |
| `login_max_failures` | 5 | Wrong passwords before the account and the IP are locked |
| `login_lock_minutes` | 15 | Lock duration |
| `allow_paid_workers` | false | Paid workers stay locked (phase 3 adds the typed PAID confirmation) |
| `max_running`, `git_hosts`, `expected_ports` | 4, github.com + gitlab.com, [] | Used from phase 2 on |

Environment: `CITY_SETTINGS` (path of the settings file), `CITY_SECRETS_DIR` (default `/run/secrets`), `CITY_PORT` in `.env` (host port, default 3032).

## Admin accounts

There is no sign-up page and no web route that creates or changes admins.

```bash
docker compose exec web city admin create <name>              # asks twice
docker compose exec web city admin create <name> --generate   # prints a random password once
docker compose exec web city admin list
docker compose exec web city admin reset-password <name> [--generate]   # also closes their sessions
docker compose exec web city admin delete <name> [--yes]
```

- Names: 1 to 32 lowercase letters, digits, `.`, `_` or `-`.
- Passwords: at least 20 characters, with letters, digits and symbols (a space is not a symbol). The CLI refuses anything weaker.
- Storage: Argon2id hashes only.

## Website security

- Session cookie `city_session`: `HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/city`. The database stores only an HMAC of its value, keyed with `session_key`.
- Sessions end after 12 hours without activity.
- 5 wrong passwords lock that account and that IP address for 15 minutes; a locked login is refused even with the right password. Every attempt is stored (`login_attempts`) and logged. The client IP comes from the `X-Real-IP` header set by nginx.
- CSRF: the login form uses a signed double-submit token; signed-in forms use the per-session token.
- Headers on every response: CSP (`default-src 'self'`, `frame-ancestors 'none'`), HSTS, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`.
- A missing account takes as long to refuse as a wrong password.
- `GET /city/health` returns `{"status": "ok", "db": "ok"}` or 503; Docker's health check runs `city health`.

## Status reporter

`ops/status.py` pushes reports to a private repo, one per city, readable only by its owner.

```bash
./ops/status.py init <git-url>     # deploy key in /srv/city/secrets, clone in /srv/city/status
./ops/status.py test               # a first report
./ops/status.py show               # queue and last reports
./ops/status.py push               # send queued reports
./ops/status.py report <kind> -m "<message>" [--rollback "<plan>"] [--wait-push 120]
```

- Each report (`reports/YYYY/MM/DD-HHMM-<kind>.md`) has the state, service health, website health, disk, memory and the last 100 log lines of each service (or of the Docker journal when Docker is down). `STATUS.md` is rewritten each time. A heartbeat older than 7 hours means the city or the VM is down.
- A redaction filter removes tokens, keys, passwords, cookies and email addresses.
- When GitHub is unreachable, reports stay as local commits and go out with the next push. With `--wait-push N` the command exits 3 if the report could not be pushed in N seconds, so a risky action can be postponed.
- systemd (as root, from `install-host.sh`): `city-status.service` reports at boot and before shutdown; `city-status-heartbeat.timer` every 6 hours.

## Testing

```bash
docker compose run --rm web pytest              # in the web image, with PostgreSQL
.venv/bin/python -m pytest                      # in a venv: the PostgreSQL tests are skipped
CITY_TEST_DSN=postgresql://... .venv/bin/python -m pytest tests/test_pg.py
.venv/bin/python -m pytest tests/test_web.py -k lock     # a single test
```

- `test_passwords.py`, `test_cli.py`: the password rule (19 characters and no symbol are refused), Argon2, the admin commands.
- `test_web.py`: base path and redirect, nothing served outside `/city`, cookie flags, CSRF, the 5-failure lock, idle expiry, logout, security headers.
- `test_pg.py`: migrations and the PostgreSQL store, in a throwaway schema.
- `test_ops.py`: redaction, the pre-push hook, status reports pushed to a local bare repo and queued when it is unreachable. The web image does not include `ops/`, so these run in the venv.

## Keeping the public repo clean

- Instance files (`settings.toml`, `.env`, `secrets/`) live outside the repo or are git-ignored.
- `ops/pre-push` refuses a push that adds a token, a private key or an instance file. `ops/make-secrets.sh` installs it; by hand: `ln -sf ../../ops/pre-push .git/hooks/pre-push`. Phase 7 adds `trivy fs --scanners secret`.
- Docs use `example.com`, never a real domain.

## Troubleshooting

- `permission denied ... /var/run/docker.sock`: `DOCKER_HOST` is not set, so the client tried the root daemon. Use `machinectl shell city@` (the profile sets it), or `export DOCKER_HOST=unix://$XDG_RUNTIME_DIR/docker.sock`.
- `Unit docker.service could not be found` for `systemctl --user`: rootless Docker is not installed for `city` yet: `dockerd-rootless-setuptool.sh install && systemctl --user enable --now docker` (step 5 of the host setup).
- `bind source path does not exist: /srv/city/settings.toml`: run `./ops/make-secrets.sh` first.
- The login page says "Your form expired": the page was open in another tab or the cookie was cleared; reload it.
