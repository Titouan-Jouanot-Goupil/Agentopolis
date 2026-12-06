# Agentopolis: full documentation

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel. One Claude planner writes the jobs and reviews the results. Everything is driven from one website. The only paid service is an existing Claude Pro subscription: workers use official CLIs and free API tiers, and a worker that could cost money stays locked.

The complete design is in [PLAN.md](PLAN.md). The city is built in ten phases (PLAN.md, "Build roadmap"). This file describes what exists today.

## Status

| Phase | What | State |
|---|---|---|
| 1 | VM setup script, `compose.yaml` with `db` and `web`, admin CLI, login page, status reporter, nginx location | Built |
| 2 | Tables, the `SKIP LOCKED` claim, the dispatcher starting one container per job, the local-model worker (Aider + Ollama), the Projects and Jobs pages with cloning from a URL | Built |
| 3 to 10 | Workers page, planner, leases and quotas, handoffs, security service, tester, city map, first project | Not started |

Phase 2 does not include yet: saved git credentials (only public repositories can be cloned), accepting a job and merging its branch (phase 4, with the planner), quota detection and sleeping workers (phase 5), handoffs between workers (phase 6), the Codex and Claude workers (phase 3 on).

## Technologies

| Category | Technology | Why |
|---|---|---|
| Language | Python 3.13 | One language for the whole city |
| Web | FastAPI, Uvicorn, Jinja templates, htmx (vendored, 2.0.4) | Server-rendered pages, no build step |
| Database | PostgreSQL 18 (official image), psycopg 3 async pool | The only channel between the website and the dispatcher (later the planner); `LISTEN/NOTIFY` wakes the dispatcher |
| Docker API | httpx over the rootless socket | The dispatcher starts hardened containers itself, without the Docker CLI |
| Local model | Ollama 0.40.21, CPU only (our slim image: the official binary and CPU libraries, 254 MB instead of about 8 GB) | A free worker that never runs out of quota |
| Worker CLI | Aider 0.86.2 (Python 3.12, its own venv in `city-worker-aider`) | Reads files, edits, commits; works with any model endpoint |
| Passwords | argon2-cffi (Argon2id) | Only hashes are stored |
| Runtime | Docker Engine with Compose, rootless, as the `city` user | No container gets more rights than `city` |
| Front door | nginx with SSL | The only way in; the city listens on `127.0.0.1:3032` |
| Status reporter | Python standard library and git | Works even when Docker and the database are down |

## Repository layout

```
pyproject.toml          package "city"; console script `city`
Dockerfile              python:3.13-slim with git and ssh, non-root user 10001 (group 0): web, dispatcher, git containers
compose.yaml            db, web, dispatcher, ollama (+ worker-aider, build only), all hardened
settings.example.toml   copied once to /srv/city/settings.toml
city/
  cli.py                city web | dispatcher | health [--dispatcher] | migrate | admin ... | project list|clone|new
  config.py             settings.toml + /run/secrets/*
  store.py              admin and session storage interface (PgStore in db.py, an in-memory one in tests)
  db.py                 async pool, numbered migrations (city/migrations/NNN_*.sql), PgStore
  records.py            projects, jobs, workers, events, git tasks; the SKIP LOCKED claim; NOTIFY
  auth/                 passwords.py, sessions.py, throttle.py, csrf.py
  web/                  app.py (mounted at base_path), pages.py, routes/{login,health,projects,jobs}.py, templates/, static/
  dispatcher/           service.py (the loop), docker.py (Engine API client and hardened container specs)
  workers/files.py      worker TOML files: validation, cost classes, the Paid locks
  projects/             urls.py (git URL allowlist, project names), gittask.py (runs inside git containers)
  adapters/             runs inside job containers, standard library only: __main__.py, common.py, aider.py
images/
  ollama/Dockerfile     CPU-only Ollama, non-root
  worker-aider/Dockerfile   Aider + the adapter (build context: the repo root)
ops/
  install-host.sh       root, once: the host setup (see below)
  make-secrets.sh       as city: secrets, settings.toml, folders, example worker files, Docker socket group
  workers/local-model.toml  the example worker file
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
| `/srv/city/workers/` | One TOML file per worker, read by the dispatcher | 750 |
| `/srv/city/projects/<name>/repo` | The project's main clone; job branches are brought back here | 770 |
| `/srv/city/projects/<name>/work/<job>` | The job's workspace: a full copy of `repo` on branch `job/<id>-<slug>` | |
| `/srv/city/projects/<name>/logs/<job>` | `job.json`, `progress.log`, `report.json`, `REPORT.md`, Aider's chat log | |
| `/srv/city/status/` | Local clone of the private status repo; reports queue here | |
| `/srv/city/home/` | HOME of `city`, including rootless Docker's data and `~/.config/docker/daemon.json` | |

Secret files are group-readable (640) inside a 700 folder because rootless Docker mounts them as owned by root inside the container; the city's container users are in group 0, so they can read them without running as root. No other user on the VM can enter the folder.

Files written by containers belong to user 10001 inside, which is a subordinate UID on the VM (for example 306608), and to group 0 inside, which is the `city` group on the VM. Containers write with umask 007, so the `city` user can still read and delete everything under `projects/` through its group. Git on the VM needs `-c safe.directory='*'` to read those repositories.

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
systemctl --user restart docker        # once: applies the socket group (see below)
./ops/status.py init git@github.com:<you>/<city-name>-status.git
#   add the printed public key to the private repo: Settings, Deploy keys, Allow write access
./ops/status.py test
docker compose --profile workers build # worker images (city-worker-aider)
docker compose up -d --build
docker compose ps                      # db, web, dispatcher, ollama: running (healthy)
docker compose exec ollama ollama pull qwen2.5-coder:3b   # the local worker's model (1.9 GB), once
```

`make-secrets.sh` can be run again after an update; it keeps what exists. Besides the secrets and `settings.toml`, it creates `/srv/city/projects` and `/srv/city/workers`, copies `ops/workers/*.toml` into an empty workers folder, and sets `"group": "0"` in `~/.config/docker/daemon.json`. That makes the rootless Docker socket belong to the `city` group, which is group 0 inside containers, so the dispatcher (user 10001, group 0) can use it. Without it, dockerd gives the socket the VM's `docker` group when the root Docker is also installed, and the dispatcher gets "permission denied".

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
| `max_running` | 4 | Job containers running at once, all workers together |
| `job_memory_mb` | 1200 | Memory cap of each job container (no swap) |
| `memory_reserve_mb` | 500 | A job starts only if `job_memory_mb + memory_reserve_mb` MB are available on the VM |
| `git_hosts` | github.com, gitlab.com | Hosts the city may clone from |
| `projects_dir`, `workers_dir` | `/srv/city/projects`, `/srv/city/workers` | Folders, the same path on the VM and in containers |
| `expected_ports` | [] | Used by the tester (phase 8) |

Environment: `CITY_SETTINGS` (path of the settings file), `CITY_SECRETS_DIR` (default `/run/secrets`), `CITY_PORT` in `.env` (host port, default 3032).

## Projects and jobs

Projects page (`/city/projects`):

- **Clone a repository:** paste an HTTPS or SSH URL; **Check** runs `git ls-remote` and shows the branches; **Clone** creates the project and clones it, with live progress. Only hosts in `git_hosts` are accepted; URLs with a user name or token, local paths, `file://`, `git://`, `ext::` and custom ports are refused. Only public repositories for now.
- **Start an empty project:** a new repository with one empty commit on `main`.
- Every project starts **paused**: press **Start** when jobs may run. **Pause** stops new claims, **Archive** hides it, **Delete** (type its name) removes its rows and its folder.
- From the command line: `docker compose exec web city project clone <url> [--name N] [--branch B]`, `city project new <name>`, `city project list`.

Jobs (on a project's page, then `/city/jobs`): a title, a goal, optional context and done criteria, a capability (`code`, `cheap`, `research`, `long_context`, `hard`), a priority and optional dependencies (job ids that must be accepted first). A job page shows its status, worker, branch, the live log while it runs, then the report: the files changed as checked by the city, and the worker's own summary. **Retry** (with feedback) and **Cancel** are there; accepting and merging come with the planner in phase 4.

Job statuses: `ready`, `claimed` (a container runs it), `in_review` (a report is in), `failed` (no report: crash, time limit, out of memory), `cancelled`, `retry` (sent back, ready again), and `accepted`, `split`, `waiting_input` for later phases.

## The dispatcher

The `dispatcher` service claims jobs and starts containers. It is the only service with the Docker socket; it has no internet access itself.

1. Every 5 seconds, or at once on `NOTIFY city_dispatch` (a new job, a project started, a git task): reload worker files that changed, return jobs whose lease expired to `ready`, run pending git tasks, then for each idle or working worker with a free slot, claim a job.
2. **Claim:** one transaction, `SELECT … FOR UPDATE SKIP LOCKED`, on the highest-priority then oldest `ready` or `retry` job whose project is active, whose dependencies are all accepted and whose capability the worker has. It gets a 10-minute lease, renewed every 15 seconds while its container runs. A job starts only if `max_running` and the worker's `max_running` allow it and the VM has the memory.
3. **Workspace:** a git container fetches the remote (each job starts from the latest default branch), then makes `work/<id>` a full copy of `repo` (no hardlinks, so a job can never change the main repository's objects) on branch `job/<id>-<slug>`, with no remote. A later attempt reuses the workspace.
4. **Job container:** from the worker's image, as user 10001, read-only, all capabilities dropped, `no-new-privileges`, a memory cap without swap, 256 processes, `/tmp` as tmpfs, and only two mounts: `work/<id>` on `/work` and `logs/<id>` on `/logs`. Network: the worker file's `network` (`models` reaches only Ollama, with no internet). It never sees the database or the Docker socket.
5. **End:** the dispatcher reads `report.json` (no symlinks, at most 256 KiB, known fields only), then a git container fetches the job's branch from the workspace into `repo` and measures it (commits, files, lines). The job goes to `in_review` with the report, or to `failed` with the reason.
6. **After a restart** (or a reboot): leftover containers are removed, claimed jobs return to `ready` with `pause_reason = reboot`, interrupted git tasks fail and their project can be cloned again.

Git work (check, clone, init, prepare, collect) always runs in a short-lived container from the `city-app` image, never in the dispatcher: hooks are off (`core.hooksPath=/dev/null`), system and global git config are ignored, only the needed protocols are allowed, and only check, clone and fetch get network access.

## Workers

A worker is one TOML file in `/srv/city/workers/`. The dispatcher reads the folder every 5 seconds: a new, changed or deleted file takes effect without a restart. A deleted file's worker becomes `removed` and keeps its history. The website and the Add worker form come in phase 3.

```toml
# /srv/city/workers/local-model.toml
name         = "Local model (Qwen2.5-Coder 3B)"
adapter      = "aider"             # claude | codex | aider | command (only aider is built so far)
capabilities = ["cheap", "code"]
max_running  = 1
enabled      = true
network      = "models"            # models (ollama only) | egress (internet) | none

[cost]
class = "free"                     # free | included | paid: required

[model]
name        = "ollama_chat/qwen2.5-coder:3b"
endpoint    = "http://ollama:11434"
edit_format = "whole"

[limits]
job_minutes = 45                   # the container is stopped after this
```

Cost classes: a file with no `[cost] class`, or one the city does not know, is treated as **paid**. A paid worker is `locked` and never runs: the first of its three locks (`allow_paid_workers = true` confirmed by typing PAID on the website) only arrives in phase 3, and the dispatcher also refuses paid workers on its own. A file with an error (unknown adapter, bad capability, missing model) shows the reason on the home page.

The adapter (`python -m city.adapters`, the entry point of every worker image) reads `/logs/job.json`, sets the job's branch, runs the CLI, appends every line to `/logs/progress.log`, commits what the CLI left uncommitted, and always writes `/logs/report.json` and `REPORT.md`: outcome (`changes`, `no_changes`, `error`, `timeout`), exit code, duration, commits, files with line counts, and the CLI's last lines. The `claude` adapter refuses to run if `ANTHROPIC_API_KEY` is set.

The aider adapter checks that the model is pulled on Ollama first, runs Aider with no repository map (short prompts for a small model), auto-commits, no shell commands, and gives Aider the tracked files the job's text names.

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
- `test_urls.py`, `test_worker_files.py`: the git URL allowlist; worker files, cost classes (missing or unknown means paid) and the Paid locks.
- `test_docker_spec.py`: every container spec is hardened (user, read-only, capabilities, memory, mounts, no socket); the Docker client.
- `test_gittask.py`, `test_adapter.py`: the git operations and the adapter with real git and a fake Aider; a hook or `core.fsmonitor` planted in a workspace never runs.
- `test_dispatcher.py`: files shared with jobs never follow symlinks; a whole run (empty project, claim, workspace, container, report, collect, retry, restart, delete) against PostgreSQL, with a fake Docker that runs the real git tasks and adapter.
- `test_phase2_pg.py`: the claim (order, dependencies, paused projects, `SKIP LOCKED` under concurrent claims, expired leases) and the Projects and Jobs pages (session, CSRF, allowlist, clone, jobs, cancel, retry, delete).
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
- The dispatcher logs `Permission denied` on `/var/run/docker.sock`: run `./ops/make-secrets.sh`, then `systemctl --user restart docker` (the socket group, see "Start the city").
- A worker shows `error` with "image ... is not built": `docker compose --profile workers build`. It becomes idle by itself once the image exists.
- A job fails with "model ... is not pulled": `docker compose exec ollama ollama pull <model>`.
- The local model is very slow (a few tokens per second): check `docker compose logs ollama | grep "CPU backend"`. If it loads `libggml-cpu-sse42.so` or `-x64.so`, the VM does not pass AVX2 to the guest; set the VM's CPU type to `host` (or at least x86-64-v3) in the hypervisor and restart the VM.
- A project stays on "Cloning" with "waiting for the dispatcher": `docker compose ps dispatcher` and `docker compose logs dispatcher`.
