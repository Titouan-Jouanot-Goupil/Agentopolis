# Agentopolis: full documentation

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel. One Claude planner writes the jobs and reviews the results. Everything is driven from one website. The only paid service is an existing Claude Pro subscription: workers run a local model or official CLIs on free logins (saved API keys for free API tiers are not built yet), and a worker that could cost money stays locked.

The complete design is in [PLAN.md](PLAN.md). The city is built in ten phases (PLAN.md, "Build roadmap"). This file describes what exists today.

## Status

What each phase and version built: [CHANGELOG.md](CHANGELOG.md). Phases 1 to 9 are built; phase 10 (a first project made by the city) has not started.

Not built yet: saved API keys (Aider workers with a free API key need Settings, Credentials, a later step), splitting a job from the Jobs page (the planner splits with its `split` tool), building images from the website (`docker compose --profile workers build` on the VM; the security service rebuilds them at night), automatic bumps of pinned tool versions (on purpose: the Security page lists new releases and you bump the pin).

The version (`0.<phase>.<fix>` from `pyproject.toml`, and the commit the image was built from) shows at the bottom of every signed-in page and on the Status page. Anonymous pages never show it.

**Public guest pages** (`/city/guest`, `/city/guest/readme`, `/city/guest/help`) show a fixed fictional city map, the README as escaped plain text, and the existing help entries. The map uses only the constants in `city/web/demo.py`; guest handlers do not read records, dispatcher state, Docker or settings, and read `README.md` only for the README page (from `/app/README.md`, or `CITY_README` when configured). README content is escaped inside a `<pre>` block, so its markup and links are displayed as text and cannot navigate outside the guest pages. If the file is unavailable, the page says so. Guest pages have no forms, htmx refresh or planner terminal and use `no-store` caching. The sign-in page links to `/city/guest`.

### Phone app

The city website is an installable free web app on Android and iPhone. Use **Install app** in the signed-in navigation or on the sign-in page at any time. Android Chrome, Edge and Samsung browsers use their install prompt when available; otherwise the button shows browser-specific steps. The button is hidden when the site is already running as an installed app. It opens at the City page and keeps its pages live; offline, it shows a short reconnect message. In the installed app, **Open the preview** opens the job's full-screen preview page in the same window, with a link back to the job and an **Open in browser** link. In a normal browser, the preview still opens in a new tab.

### Website style

The shared responsive layout, light and dark color tokens, component rules and contrast ratios are documented in [docs/design/STYLE.md](docs/design/STYLE.md). The sticky header uses a current-page highlight and a phone drawer; tables use stacked rows where their templates support it and a labelled horizontal scroller where their columns need to stay intact.

The Workers page's **Proposals** tab reads `city/workers/proposals.toml`, a hand-maintained list of setups with public source links. It lists Codex, Aider with Ollama, Antigravity, Copilot, Kiro and Grok; a test fails when a worker that needs a login has no proposal. Its Add links prefill only recognized New worker fields. Paid proposals are hidden while `allow_paid_workers = false`. Update the documented limits and source links when maintaining the list.

## Technologies

| Category | Technology | Why |
|---|---|---|
| Language | Python 3.13 | One language for the whole city |
| Web | FastAPI, Uvicorn, Jinja templates, htmx (vendored, 2.0.4) | Server-rendered pages, no build step |
| Database | PostgreSQL 18 (the official image, rebuilt here as `city-db` with Debian's latest fixes), psycopg 3 async pool | The only channel between the website, the dispatcher and (through the website's API) the planner; `LISTEN/NOTIFY` wakes the dispatcher |
| Docker API | httpx over the rootless socket | The dispatcher starts hardened containers itself, without the Docker CLI |
| Local model | Optional Ollama 0.40.21, CPU only (our slim image: the official binary and CPU libraries, 254 MB instead of about 8 GB) | A free worker that never runs out of quota |
| Worker CLI | Aider 0.86.2 (Python 3.12, its own venv in `city-worker-aider`) | Reads files, edits, commits; works with any model endpoint |
| Worker CLI | Grok CLI 2.0.15 (xAI Grok Build, SHA-256 from xAI's .sha256, in `city-worker-grok`) | Coding with a free Grok account |
| Worker CLI | Kiro CLI 3.9.0 (Amazon, SHA-256 from Kiro's release index, in `city-worker-kiro`) | Coding with a free AWS Builder ID |
| Worker CLI | GitHub Copilot CLI 1.0.121 (npm `@github/copilot`, SHA-512 lockfile, in `city-worker-copilot`) | Coding with a GitHub Copilot Free login |
| Worker CLI | Antigravity CLI 1.5.28 (the official static binary, SHA-256 from GitHub's release digest, in `city-worker-antigravity`) | Coding with a free Google login |
| Worker CLI | Codex CLI 0.172.0 (the official static binaries `codex` and `codex-code-mode-host`, SHA-256 pinned, plus ripgrep, gcc and make, in `city-worker-codex`) | Coding with a free ChatGPT login |
| Planner | Claude Code 2.1.332 (native binary, SHA-256 pinned from the release manifest), tmux 3.5a, ttyd 1.7.7 (static build, SHA-256 pinned), the Docker CLI with Compose and Buildx (the security image's pins), ssh, git, gcc and make, in `city-planner` | Your Pro subscription plans and reviews; the website shows its terminal |
| Terminal relay | websockets 17 | Uvicorn serves the browser's WebSocket; the proxy reaches ttyd's unix socket |
| Passwords | argon2-cffi (Argon2id) | Only hashes are stored |
| Runtime | Docker Engine with Compose, rootless, as the `city` user | No container gets more rights than `city` |
| Front door | nginx with SSL | The only way in; the city listens on `127.0.0.1:3032` |
| Security | Trivy 0.76.2, Docker CLI 29.10.1 with Compose v5.8.1 and Buildx v0.39.1 (all SHA-256 pinned, in `city-security`) | Scans, rebuilds and rollouts through the rootless socket |
| Tester | testssl.sh 3.2, ZAP 2.17.1, Nuclei 3.11.1 with its templates baked in (images `city-scanner-testssl`, `city-scanner-zap`, `city-scanner-nuclei`, non-root), Playwright 1.65.3 with Chromium (`city-scanner-layout`) | TLS settings, a passive scan of the live site, attack scans of a throwaway copy |
| Status reporter | Python standard library and git | Works even when Docker and the database are down |

## Repository layout

```
pyproject.toml          package "city"; console scripts `city`, `city-security`, `city-tester`
Dockerfile              python:3.13-slim with git and ssh, non-root user 10001 (group 0): web, dispatcher, git containers;
                        a build stage reads the commit from .git into /app/build.json (only that file reaches the image)
compose.yaml            db, web, dispatcher, planner, security, tester (+ optional ollama, worker, preview and scanner images: build only), all hardened
settings.example.toml   copied once to /srv/city/settings.toml
city/
  cli.py                city web | dispatcher | health [--dispatcher] | migrate | admin ... | project list|clone|new
  config.py             settings.toml + /run/secrets/*
  store.py              admin and session storage interface (PgStore in db.py, an in-memory one in tests)
  db.py                 async pool, numbered migrations (city/migrations/NNN_*.sql), PgStore
  records/              every query, one file per subject: jobs.py (the SKIP LOCKED claim), workers.py, projects.py, city_state.py (small state,
                        live map, previews, phones, events), planning.py (reviews, issues, chat), security.py, testing.py; base.py (pool, NOTIFY)
  notify_push.py        database-backed VAPID keys and best-effort Web Push delivery
  version.py            the city's version: package version and the image's commit
  issues.py             fetches the repo owner's issues and changed owner comments for issue runs (standard library)
  audits.py, autofix.py, chat.py, chatfiles.py, chatguard.py, forecast.py, fullstop.py, news.py, schedule.py   one feature each, described in its docstring
  auth/                 passwords.py, sessions.py, throttle.py, csrf.py
  web/                  app.py (mounted at base_path), pages.py, needs.py (the shared Needs you items), admin_notes.py (section extraction and formatting), citymap.py (the City page's view, charts, task graph), maplayout.py (the map designs that draw their own picture), help.py (the texts of the "?" help), i18n.py (languages), locales/ (one JSON file per language), routes/{login,health,city,projects,jobs,workers,settings,planner,status,usage,admin_notes,security,api}.py, templates/, static/
  dispatcher/           service.py (the loop, the claims), picker.py (which worker may take which job), job_runs.py (one job's run, from its claim to its next status), planner_runs.py (reviews, audits, issue runs, the release), git_runs.py (git
                        containers, previews, restarts), worker_care.py (test, login, waking up), upkeep.py (what goes, daily ideas, credential
                        checks), watchers.py (settings, notes, live numbers), prereview.py, quota.py, cleanup.py, helpers.py, ideas.py (daily report-only project ideas), settings_watch.py (safe settings.toml change diffs), docker.py (Engine API client and hardened container specs), quota.py (when a sleeping worker wakes), stats.py (the Status page's numbers),
                        live.py (the City page's live sample, every 2 s), previews.py (preview builds and build checks),
                        deps.py (dependency installs shared read-only, one per lockfile)
  workers/              files.py (worker TOML validation, cost classes, the Paid locks and safe writes),
                        capabilities.py (pure job-history recommendation rules)
  projects/             urls.py (git URL allowlist, project names), gittask.py (runs inside git containers),
                        credentials.py (saved git credentials, the credential helper, pinned SSH host keys)
  adapters/             runs inside worker containers, standard library only: __main__.py (run | test | login | version), common.py, cli_base.py (what the signed-in CLIs share), handoff.py, aider.py, codex.py,
                        antigravity.py, claude.py, copilot.py, grok.py, kiro.py, drill.py (the tester's drill jobs: no model)
  planner/              runs in the planner image, standard library only: __main__.py (start | session | health | idle | review),
                        review.py (automatic reviews), projects-notes.md
  mcp/                  the city MCP server (stdio JSON-RPC, standard library only), run by Claude Code in the planner
  security/             the security service: service.py (the loop, the nightly), scan.py, trivy.py, patch.py (patch runs), images.py (the image catalog),
                        compose.py, smoke.py, backup.py, restore.py (what a backup holds and puts back, shared by `ops/restore.py` and the tester), diskclean.py, selfdeploy.py, selfupdate.py, summary.py, releases.py, report.py (requests to the status reporter), cli.py (`city-security`)
  tester/               the tester: service.py (the loop and the schedule), run.py (test runs, findings, reports), health.py, website.py,
                        scanners.py (testssl.sh, ZAP, Nuclei in short-lived containers), attack.py and attack.yaml (the throwaway copy),
                        probe.py (the attack scan's own tests), secrets_probe.py and secrets_probe.js (the path-only probe for Python and Node positions), secret_drill.py (worker, preview and planner review-run checks), drills.py (the crash drills), restore.py, review.py, incidents.py (incident reports), cli.py (`city-tester`)
images/
  db/Dockerfile         postgres:18 with apt-get upgrade, so it can be rebuilt, tested and rolled back like the others
  security/             Dockerfile (Trivy, Docker CLI, Compose, Buildx: SHA-256 checked), canary.yaml (the throwaway stack)
  ollama/Dockerfile     CPU-only Ollama, non-root
  worker-aider/Dockerfile   Aider, Node.js + the adapter (build context: the repo root)
  worker-codex/Dockerfile   the Codex CLI and its code-mode host (fetch_codex.py checks each SHA-256), Node.js + the adapter
  worker-claude/Dockerfile  Claude Code (same pin and SHA-256 as the planner's), Node.js + the adapter (audit days)
  worker-grok/Dockerfile  the Grok CLI (fetch_grok.py checks the SHA-256 xAI publishes), Node.js + the adapter
  worker-kiro/Dockerfile  the Kiro CLI (fetch_kiro.py checks the SHA-256 Kiro publishes), Node.js + the adapter
  worker-copilot/Dockerfile  the GitHub Copilot CLI (package.json + package-lock.json: npm ci checks each SHA-512), unpacked into the image, Node.js + the adapter
  worker-antigravity/Dockerfile  the Google Antigravity CLI (fetch_antigravity.py checks the SHA-256 GitHub publishes), Node.js + the adapter
  planner/                  Dockerfile (Claude Code, ttyd, the Docker CLI with Compose and Buildx, ssh), fetch.py (SHA-256 check),
                            Claude Code's managed-settings.json, managed-mcp.json and CLAUDE.md (the planner's rules), tmux.conf
  scanners/                 testssl/, zap/, nuclei/: the tester's scanners, rebuilt and patched like every other image
  preview/Dockerfile        Node.js (npm, corepack) for preview builds, non-root
ops/
  install-host.sh       root, once: the host setup (see below)
  make-secrets.sh       as city: secrets, settings.toml, folders, example worker files, Docker socket group
  workers/*.toml        example worker files: local-model (enabled), codex-free (disabled until you log in)
  status.py             the status reporter
  restore.py            as city: check a backup, restore the city from it (database, settings, worker files, planner notes)
  ship.py               tests, merges and deploys what is committed in /srv/city/app, one image after the other
  code_health.py        the code in numbers (AUDIT.md): noodle index, silent failures, cost of change
  wake.py               the host timer's half of a full stop
  secretscan.py         secret patterns shared by status.py and pre-push
  pre-push              git hook that refuses secrets and instance files
  systemd/              boot/shutdown report unit, heartbeat service and timer; user/: the path unit that answers the security service
  nginx/city.location.conf
tests/                  pytest
.claude/skills/         Claude Code skills for working on the city: city-readme, city-settings-files, city-feature-log,
                        city-tests-metiers (each with evals/ test cases); the planner gets a copy at each start
```

## The `/srv/city` folder

Everything the city writes lives under `/srv/city`; only `app/` is in this repo.

| Path | What | Mode |
|---|---|---|
| `/srv/city/app` | This repo | |
| `/srv/city/settings.toml` | Instance settings (base path, limits); the planner may edit it | 660 |
| `/srv/city/secrets/` | `db_password`, `session_key`, `planner_token`, `city_push_key` (the planner's copy of the repo's push key, or empty), `status_deploy_key` | folder 700, files 640 (key 600) |
| `/srv/city/secrets/git/` | Saved git credentials (Settings, Git credentials), one JSON file each | folder 2770, files 640 |
| `/srv/city/workers/` | One TOML file per worker, read by the dispatcher, written by the Workers page | folder 770, files 660 |
| `/srv/city/projects/<name>/repo` | The project's main clone; job branches are brought back here | 770 |
| `/srv/city/projects/<name>/work/<job>` | The job's workspace: a full copy of `repo` on branch `job/<id>-<slug>` | |
| `/srv/city/projects/<name>/logs/<job>` | `job.json`, `progress.log`, `report.json`, `REPORT.md`, Aider's chat log | |
| `/srv/city/projects/<name>/preview/<job>` | A preview build's copy of the job's branch, removed after the build | |
| `/srv/city/previews/<job>` | Built previews, written by the dispatcher, served read-only by the website | 2770 |
| `/srv/city/cache/deps/<project>/<key>/node_modules` | Shared dependency installs, one per lockfile (the last `deps_keep` per project), written by the dispatcher | 2770 |
| `/srv/city/status/` | Local clone of the private status repo; reports queue here | |
| `/srv/city/status/requests/` | Report requests from the security service, answered by the status reporter; never committed | 2775 |
| `/srv/city/wake/` | Full stop: `wake-at` written by the security service, `timer-ok` and `wake.log` written by `ops/wake.py`; read-only in the website | 2775 |
| `/srv/city/security/` | The security service's clean clone for builds (`build/`), the throwaway stack's secrets (`canary/`), the VM's package list (`vm/`) | 2770 |
| `/srv/city/backups/` | Database dumps: 3 daily, 2 weekly and 1 monthly by default (`security_keep_*`) | 2770 |
| `/srv/city/tester/` | The tester's work: the code review's export of `HEAD`, the attack scan's throwaway secrets (`attack/`), the last layout check's screenshots (`layout/`, read by the website) | 2770 |
| `/srv/city/home/` | HOME of `city`, including rootless Docker's data and `~/.config/docker/daemon.json` | |

Secret files are group-readable (640) inside a 700 folder because rootless Docker mounts them as owned by root inside the container; the city's container users are in group 0, so they can read them without running as root. No other user on the VM can enter the folder.

Files written by containers belong to user 10001 inside, which is a subordinate UID on the VM (for example 306608), and to group 0 inside, which is the `city` group on the VM. Containers write with umask 007, so the `city` user can still read and delete everything under `projects/` through its group. Git on the VM needs `-c safe.directory='*'` to read those repositories.

## Starting your own city

Windows 11 with WSL2: [installation guide](ops/WINDOWS.md).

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
6. Turns on `unattended-upgrades` for Debian security and Docker updates, with `needrestart` and a reboot at 06:30 when needed (`--no-auto-reboot` turns the reboot off, for VMs shared with other projects).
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
./ops/status.py install-user-units     # answers the security service's report requests (a systemd user unit, no root)
docker compose --profile workers build # worker images (city-worker-aider, city-worker-codex, city-worker-antigravity, city-worker-copilot, city-worker-kiro, city-worker-grok, city-worker-claude) and city-preview
docker compose --profile scanners build   # the tester's scanners (testssl.sh, ZAP, Nuclei: about 6 GB)
docker compose up -d --build
docker compose ps                      # db, web, dispatcher, planner, security, tester: running (healthy)
```

Ollama and its local-model worker are optional. To enable the local worker, start Ollama with its profile and pull the model once:

```bash
docker compose --profile local-model up -d ollama
docker compose exec ollama ollama pull qwen2.5-coder:3b   # the local worker's model (1.9 GB)
docker compose exec ollama ollama pull qwen2.5-coder:7b   # better, if the CPU has AVX2 (4.7 GB; about 3 tokens/s on 4 cores): set [model] name to ollama_chat/qwen2.5-coder:7b
```

To turn the local model off and free its downloaded model space, stop Ollama, then remove its volume and image:

```bash
docker compose --profile local-model rm -sf ollama
docker network rm city_models    # the dispatcher sees the local model as off only when this network is gone
docker volume rm city_ollama
docker image rm city-ollama:latest
```

The volume removal deletes Ollama's downloaded models. Leave the local-model worker file in place; the dispatcher reports it as unavailable while Ollama is off and makes it available again when the service starts.

`make-secrets.sh` can be run again after an update; it keeps what exists, and creates secrets added since (phase 4: `planner_token`; 0.9.7: `city_push_key`, a copy of `~/.ssh/city_code` from PLAN.md, or empty when there is none, and then the planner cannot push). Besides the secrets and `settings.toml` (660: the planner may edit it), it creates `/srv/city/projects`, `/srv/city/workers`, `/srv/city/security`, `/srv/city/tester`, `/srv/city/backups`, `/srv/city/previews`, `/srv/city/cache/deps` and `/srv/city/secrets/git`, copies `ops/workers/*.toml` into an empty workers folder, and sets `"group": "0"` in `~/.config/docker/daemon.json`. That makes the rootless Docker socket belong to the `city` group, which is group 0 inside containers, so the dispatcher (user 10001, group 0) can use it. Without it, dockerd gives the socket the VM's `docker` group when the root Docker is also installed, and the dispatcher gets "permission denied".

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

### 4. Updating (as `city`)

```bash
git pull && ./ops/make-secrets.sh && docker compose build && docker compose --profile workers build && docker compose up -d
```

`make-secrets.sh` creates the secrets and folders a new version needs and keeps the rest. Worker images carry their own copy of `city/adapters`: a worker whose image is older than the city takes no job until it is rebuilt (see Troubleshooting).

## Configuration

`/srv/city/settings.toml` (all keys optional; see `settings.example.toml`):

| Key | Default | Meaning |
|---|---|---|
| `base_path` | `/city` | Every page, route, asset and cookie lives under it; `/city` redirects to `/city/` |
| `port` | 3032 | The port `city web` listens on inside its container (1 to 65535; the host port is `CITY_PORT` in `.env`) |
| `db_host`, `db_port`, `db_name`, `db_user` | `db`, 5432, `city`, `city` | The database; its password is the `db_password` secret |
| `secrets_dir` | `/run/secrets` | Where the containers find their secret files (`CITY_SECRETS_DIR` overrides it) |
| `session_idle_hours` | 12 | Sessions end after this long without activity |
| `login_max_failures` | 5 | Wrong passwords before the account and the IP are locked |
| `login_lock_minutes` | 15 | Lock duration |
| `allow_paid_workers` | false | First lock of Paid workers: true **and** PAID typed on the Settings page; false also clears that confirmation. The dispatcher watches settings.toml for changes and highlights this key on Security |
| `max_running` | 4 | Job containers running at once, all workers together (0 to 32) |
| `job_memory_mb` | 1200 | Memory cap of each job container (no swap) |
| `memory_reserve_mb` | 500 | A job starts only if `job_memory_mb + memory_reserve_mb` MB are available on the VM |
| `git_hosts` | github.com, gitlab.com | Hosts the city may clone from |
| `git_credentials_dir` | `/srv/city/secrets/git` | Saved git credentials of private repositories |
| `projects_dir`, `workers_dir` | `/srv/city/projects`, `/srv/city/workers` | Folders, the same path on the VM and in containers |
| `jobs_cleanup_days` | 30 | Finished jobs retained before cleanup (0 disables job deletion; 0 to 3650) |
| `jobs_archive_days` | 90 | Archive JSONL entries retained (1 to 3650 days) |
| `previews_keep_days` | 2 | Built previews retained after accepted, cancelled, failed or split jobs (0 disables expiry; 0 to 3650 days) |
| `compose_project` | `city` | The compose project: the prefix of the networks (`city_egress`) and volumes (`city_planner-home`) the dispatcher uses |
| `git_image` | `city-app:latest` | Image of the short-lived git containers |
| `planner_socket` | `/run/planner/ttyd.sock` | ttyd's socket in the volume shared by planner and web |
| `security_nightly_utc` | `"03:30"` | When the nightly starts (UTC): scan, backup, release check, patch run. A night missed by more than 3 hours (VM off) waits for the next one |
| `security_auto_patch` | true | false: the nightly only scans, backs up and checks releases; patch from the Security page |
| `security_keep_backups` | 3 | Daily dumps kept in `/srv/city/backups` (1 to 365) |
| `security_keep_weekly_backups` | 2 | Weekly dumps kept (0 to 52) |
| `security_keep_monthly_backups` | 1 | Monthly dumps kept (0 to 24) |
| `security_require_report` | true | Postpone a rollout whose pre-flight report could not be pushed to the status repo (a run carrying a Critical fix goes on anyway) |
| `city_update_repo` | `""` | Public `owner/repo` checked for tagged city releases; empty disables the check |
| `city_update_mode` | `"notify"` | `notify` or `auto`; auto fast-forwards a clean checkout after the 7-day cool-down only when the current HEAD is an ancestor of the release, then runs the normal nightly image patch |
| `city_self_project` | `""` | the city's own project (e.g. `agentopolis-main`): each night its default branch is fast-forwarded into /srv/city/app and every image deployed; a failed deploy goes back and files a fix job. Empty: off |
| `display_timezone` | `"UTC"` | Zone of every date shown on the website (IANA name, for example `Europe/Paris`), with its abbreviation; editable on the Settings page. Storage, logs, schedules and the settings that are times stay in UTC, and their fields show the local equivalent |
| `city_publish_after_hours` | `24` | self-publish: a self-deployed commit that ran this long (1-168 h) with no failed patch run gets a pull request (branch `agentopolis/release-<commit>`) |
| `expected_ports` | [] | Other public ports on this VM (besides 22, 80 and 443), so the tester does not report them |
| `public_url` | `""` | The city's public address (`https://example.com/city/`): the website checks, TLS and the ZAP baseline need it. Without it, the website checks use the web container and the passive scan is off |
| `tests_enabled` | true | false: no scheduled test; Run now still works |
| `tester_health_minutes` | 15 | Health checks, every N minutes (5 to 1440) |
| `tester_website_hours` | 6 | Website checks, every N hours (1 to 168) |
| `tester_passive_utc` | `"08:00"` | The daily ZAP baseline of the live site (UTC) |
| `tester_weekly_day` | `"sun"` | The day of the weekly tests (`mon` to `sun`) |
| `tester_attack_utc`, `tester_drills_utc`, `tester_restore_utc`, `tester_review_utc` | `"06:00"`, `"07:00"`, `"08:30"`, `"09:00"` | The weekly tests (UTC), after the security night and away from the VM's 06:30 local reboot. A test missed by more than 3 hours (VM off) waits for the next week |
| `tester_drills` | true | false: no scheduled crash drills |
| `previews_dir` | `/srv/city/previews` | Built previews (the same path on the VM and in containers) |
| `preview_image` | `city-preview:latest` | Image of the preview builds |
| `preview_memory_mb` | 2048 | Memory cap of a preview build (512 to 8192); a build counts toward `max_running` |
| `preview_minutes` | 20 | A preview build stops after this long (1 to 120) |
| `deps_dir` | `/srv/city/cache/deps` | Shared dependency installs (one per lockfile) |
| `deps_keep` | 2 | Installs kept per project (1 to 20) |
| `build_on_review` | true | Build each job with commits when it reaches review (its build check) |
| `planner_auto_review` | true | Automatic reviews: the dispatcher starts a headless planner run when jobs reach review |
| `planner_review_minutes` | 30 | At least this long between two automatic reviews (5 to 1440) |
| `planner_reviews_per_day` | 16 | At most this many automatic reviews in 24 hours (1 to 200) |
| `planner_idle_minutes` | 10 | Your own planner session must have been quiet this long (0 to 240) |
| `planner_review_timeout_minutes` | 40 | An automatic review stops after this long (5 to 180) |
| `planner_image` | `city-planner:latest` | Image of the automatic reviews' containers |
| `planner_token_file` | `/srv/city/secrets/planner_token` | The planner token on the VM, mounted read-only into the automatic reviews' containers |
| `issues_repo` | empty (off) | The GitHub repository (`owner/name`) whose owner's open issues and recent closed issues with new owner comments become issue runs |
| `issues_project` | empty | The city project the issue runs file their jobs in |
| `issues_check_minutes` | 60 | How often the dispatcher reads the issues (15 to 1440) |
| `issues_per_run` | 5 | At most this many issues in one issue run (1 to 20) |
| `ideas_max_open` | 7 | No new daily idea is filed while this many ideas (waiting to run, running or in review) are open, all projects together (1 to 50) |
| `docker_build_cache_gb` | 4 | Docker build cache kept after every patch run and watchdog disk cleanup (1 to 100 GB). Raise it if builds are slow due to cache misses; lower it to keep the disk smaller |
| `patch_min_free_gb` | 10 | GB free on the city's data disk required before a patch run starts building. If below, cleanup runs first; if still below, the run is refused with a message on the Security page and in the Needs-you box (1 to 200) |
| `incident_minutes` | 1 | A service down, or a worker in error, this long: a banner on every page and one incident report |

The Settings page shows each key in the explicit `EDITABLE` allowlist in
`city/config.py` with a short explanation from `SETTING_HELP`, its value from the settings loaded at startup, and any
PostgreSQL override. The web app applies a saved override immediately; the
dispatcher applies it within 60 seconds. Editing `settings.toml` while the
services run does not reload those settings: the dispatcher records the change
for review, and a service restart loads the new file values.
Administrators can save an override or reset it to the file value. The web app
applies a save immediately; the dispatcher refreshes overrides within 60
seconds. Security settings, login/session policy, self-update, issue source,
git hosts, ports, all tester settings (including tester attack scope), paid
work, API keys and providers, credentials, `base_path`, and `public_url`
remain file-only. These overrides are ordinary settings and are not listed on
the Security page.

Environment: `CITY_SETTINGS` (path of the settings file), `CITY_SECRETS_DIR` (default `/run/secrets`), `CITY_PORT` in `.env` (host port, default 3032).

The workspace of an accepted or cancelled job (`<project>/work/<id>`) is removed within a minute: its branch is in `<project>/repo`, and its logs stay.

The dispatcher checks job cleanup once an hour. It can delete only accepted,
cancelled, failed and split jobs older than `jobs_cleanup_days`. A job stays if
any unfinished job depends on it or has it as its parent. Before deletion, one
JSON line is appended to `/srv/city/projects/.archive/jobs.jsonl`; entries older
than `jobs_archive_days` are pruned on the same pass. Cleanup removes that job's
`logs/<id>/` and `work/<id>/` folders and removes only its `job/<id>-*` branches
that Git confirms are merged. Unmerged branches remain. Cleanup paths are kept
inside `projects_dir`.
The hourly cleanup also removes a finished job's built preview after
`previews_keep_days`, even when the job record is retained for longer. A value
of 0 keeps previews until their job is deleted.

## Projects and jobs

Projects page (`/city/projects`):

- **Clone a repository:** paste an HTTPS or SSH URL; **Check** runs `git ls-remote` and shows the branches; **Clone** creates the project and clones it, with live progress. Only hosts in `git_hosts` are accepted; URLs with a user name or token, local paths, `file://`, `git://`, `ext::` and custom ports are refused. For a private repository, pick a saved **credential** (below); a project's page can change it later.
- **Start an empty project:** a new repository with one empty commit on `main`.
- Every project starts **paused**: press **Start** when jobs may run. **Pause** stops new claims, **Archive** hides it, **Delete** (type its name) removes its rows and its folder.
- From the command line: `docker compose exec web city project clone <url> [--name N] [--branch B]`, `city project new <name>`, `city project list`.

- **Daily ideas:** on a project's page, enable suggestions, choose a UTC time (`HH:MM`) and focus (new feature, improve existing, or both). Off by default. Set up to 10 topics, one per line and at most 200 characters each, and choose one to five ideas per day (default one). Once due, the dispatcher files that many report-only idea jobs, rotating topics with a saved per-project index. Without topics, it keeps using the selected focus. Topic titles include the date and up to 60 topic characters; prompts include the full topic. The context lists the previous 30 idea titles, open job titles and previous ideas on the current topic to avoid repeats. Each job requires a `research` capable worker, tells it the project repository is its current working directory and to start by reading `README.md` there, and asks it to make no file changes or commit. The suggestion is a report for the admin; it never becomes work unless the admin chooses **Turn into a job** on its review page. The form fills its fields from the report's title, reason, files and done criteria; the admin can edit them before submitting. This creates a ready `research` job of kind `work` in the same project and accepts the idea. **Dismiss** cancels the idea. Ideas cannot be retried, accepted as work, or merged as branches.

Jobs (on a project's page, then `/city/jobs`): a title, a goal, optional context and done criteria, a capability (`code`, `cheap`, `research`, `long_context`, `hard`), a priority and optional dependencies (job ids that must be accepted first). A job page shows its status, worker, branch, the live log while it runs, then the report: the files changed as checked by the city, and the worker's own summary. **Accept** (a job in review met its done criteria: jobs that depend on it can start), **Retry** (with feedback) and **Cancel** are there. Cancel works on any job not accepted yet: it stops a running one and drops one in review or failed (a duplicate, an abandoned idea). Jobs are never deleted: a cancelled job keeps its history and stays under the `cancelled` filter, and Retry brings it back. The Jobs page has a search box (`?q=`, a case-insensitive match on the title, or an exact job id) and a project menu (`?project=<id>`); both combine with the status tabs (`?status=`), which keep them, and the tab counts do not change. Merging an accepted branch into the project is the planner's step, in `<project>/repo`.

Job statuses: `ready`, `claimed` (a container runs it), `in_review` (a report is in), `accepted`, `failed` (no report: crash, time limit, out of memory), `cancelled`, `retry` (sent back, ready again), `split` (replaced by smaller jobs; jobs that waited for it wait for all of them), and `waiting_input` (questions for you, see Task graphs, diffs, previews and questions).

A clone the planner asks for (`clone_repo`) appears on the Projects page as `awaiting_approval`: nothing is downloaded until you press **Approve and clone** (or **Reject**) on its page. For a private repository, pick its credential on that page first.

### Private repositories: git credentials

Settings, **Git credentials** (`/city/settings#git`) keeps one JSON file per credential in `/srv/city/secrets/git` (folder 2770, files 640, never overwritten). A token or a private key is never shown again; only the website writes the folder, and the dispatcher reads it.

- **Deploy key (recommended):** **Create key** makes an ed25519 key pair with `ssh-keygen`. The page shows the public half: add it to the repository's deploy keys (GitLab: Settings, Repository, Deploy keys; GitHub: Settings, Deploy keys) without write access, then clone with the SSH URL (`git@gitlab.com:you/repo.git`). Nothing secret passes through your browser.
- **HTTPS token:** a GitLab project access token (role Reporter, scope `read_repository`) or a GitHub fine-grained token (Contents: read-only), for one repository and one host, with the HTTPS URL. For pull requests (below), the token needs write access: GitLab role Developer with `write_repository`; GitHub Contents and Pull requests read and write.
- The clone form and the Check button refuse a credential that cannot work for the URL (a deploy key with an HTTPS URL, a token for another host). A credential used by a project cannot be deleted; delete it on the git host too.
- Only the git containers that need it (check, clone, and the fetch before each job) get it: the dispatcher mounts that one file read-only at `/run/city-git/credential.json`. A token reaches git through a credential helper (`python -m city.projects.gittask credential`, configured by environment) that answers only for the token's host over HTTPS: it is never in a URL, an argument, an environment variable or `.git/config`. A deploy key is copied to a 0600 file on the container's tmpfs. Job containers never see a credential: workers do not push.
- SSH host keys of github.com and gitlab.com are pinned (ed25519, checked against the published fingerprints): a changed key is refused. Other hosts in `git_hosts` are trusted on first use, within one container.

### Pull requests

The planner can have its work pushed and a pull request opened, but it never holds a key: the city pushes.

- **Turn it on per project:** **Pull requests, Turn on** on the project's page (off by default). It needs the project's credential with write access: a deploy key with "write access" ticked, or a token that can push.
- The planner calls `open_pull_request` (title, description, optional branch and source). The website's API queues a `push` git task; the dispatcher runs it:
  1. when the project has build settings, the branch is exported and built first, with the shared install (below). A branch that does not build is never pushed;
  2. a git container with the project's credential copies the branch into a bare repository in its `/tmp` (through `git fetch`, so nothing of `<project>/repo`'s config, which the planner can write, runs while the credential is mounted), then pushes it to `agentopolis/<branch>` on the project's URL from the database;
  3. **GitLab:** push options open (or update) the merge request into the default branch. **GitHub:** a token opens the pull request through the REST API; a deploy key can only push, and the task returns the link that opens it in one click.
- Never the default branch, never forced: a remote branch that moved is refused. One push per project at a time. The project's page lists the last pushes and their links.
- **Nightly credential check:** for each active project with pull requests on, the dispatcher runs `git push --dry-run` of the default branch to `agentopolis/credential-check` (git task op `pushcheck`, `city/projects/gittask.py`) once a night (after 03:00 UTC) and right after the project's credential, or URL, changes. A dry run asks the remote for write access and writes nothing. A refusal puts an item in Needs you and on the project's page, with the provider's message and the steps to repair a deploy key or a token; it goes away by itself when a later check passes. A network error is no verdict: the earlier verdict stays and the next night tries again. Secrets are removed from every message. The last check of each project is in `city_state`, key `credential_checks`.

## Dependencies and build checks

- **Installed once per lockfile:** for a project with preview settings and a `package.json` (not a workspace or Yarn Plug'n'Play), the install command runs once, in a container from `city-preview` (internet for the registry, no secret mounted, only a folder with `package.json` and the lockfiles), into `/srv/city/cache/deps/<project>/<key>/node_modules`. The key hashes the install command, the preview image and the manifest files: a job that changes none of them reuses the install. A half install is never used (it is renamed when it succeeded). The last `deps_keep` installs per project are kept; installs of deleted projects go within an hour.
- **Mounted read-only** at `node_modules` in each job container (`/work/node_modules`), preview build and push build, with in-memory folders over the caches tools write there (`.cache`, `.vite`, `.vite-temp`, `.astro`). A preview build with the shared install runs without the internet. `.git/info/exclude` in each workspace lists `/node_modules/`, so it is never committed.
- **Workers build their work:** the worker images carry Node.js and npm (copied from `node:24-trixie-slim`, as in `city-preview`). Codex gets the build command in its prompt ("## Build": run it, fix what your change broke, never install); Aider runs it after its edits (`--test-cmd`, `--auto-test`). The local model, which has no internet, builds too.
- **A build check for each job:** a job that reaches review with commits gets its preview built (`build_on_review`). The job's page shows it under "Preview and build check"; the planner reads it in `get_report` (`build`: status, commit, the end of its log) and asks for another with `build_job`.
- Measured on a Next.js 16 static site with 365 packages: the install takes about 100 s and 800 MB once; each build then takes 35 to 45 s, within the job's 1200 MB memory cap.

## The dispatcher

The `dispatcher` service claims jobs and starts containers through the rootless Docker socket, which only the planner, the security service and the tester hold besides it. It has no internet access itself.

1. Every 5 seconds, or at once on `NOTIFY city_dispatch` (a new job, a project started, a git task): reload worker files that changed, return jobs whose lease expired to `ready`, wake sleeping workers whose time has come, run pending git tasks, then for each idle or working worker with a free slot, claim a job.
2. **Claim:** one transaction, `SELECT … FOR UPDATE SKIP LOCKED`, on the highest-priority then oldest `ready` or `retry` job whose project is active, whose dependencies are all accepted and whose capability the worker has. It gets a 10-minute lease, renewed every 15 seconds while its container runs. A job starts only if `max_running` and the worker's `max_running` allow it and the VM has the memory.
3. **Workspace:** a git container fetches the remote, then makes `work/<id>` a full copy of `repo` (no hardlinks, so a job can never change the main repository's objects) on branch `job/<id>-<slug>`, with no remote. A later attempt reuses the workspace.
   - **Start point:** `repo`'s own default branch, where the planner merges accepted jobs, even when nothing was pushed. Only if the remote moved ahead and the local branch has no commits of its own does the job start from the remote's latest commit.
   - **Dependencies:** the branches of the jobs it depends on (all accepted) that the start point lacks are merged into the workspace, because the planner may accept a job before merging it. Their work is in the job's base, and the job's own diff starts after them (`base_commit`). The job's events show "dependencies merged". If they conflict, the job fails with the reason: merge them in `repo` by hand, then retry.
4. **Job container:** from the worker's image, as user 10001, read-only, all capabilities dropped, `no-new-privileges`, a memory cap without swap, 256 processes, `/tmp` as tmpfs, and only two mounts: `work/<id>` on `/work` and `logs/<id>` on `/logs`, plus the project's shared dependency install, read-only, at `/work/node_modules` when it has one. Network: the worker file's `network` (`models` reaches only Ollama, with no internet). It never sees the database or the Docker socket.
5. **End:** the dispatcher reads `report.json` (no symlinks, at most 256 KiB, known fields only; the previous run's file is deleted before each start, so it can never pass for this run's), then a git container fetches the job's branch from the workspace into `repo` and measures it (commits, files, lines). Then:
   - a report: `in_review`;
   - a report with outcome `quota`: the worker sleeps and the job goes back to `ready` for any worker (below);
   - **killed from outside** with no report (exit 137 or 143: `docker kill`, a removed container, the host's OOM killer, a Docker restart): back to `ready` with `pause_reason = killed`, same attempt, same workspace. The third kill in a row fails the job instead of looping; Retry starts the count again;
   - **out of memory** (the container hit its own cap, `OOMKilled`): only that container stopped, so the job goes back to `ready` with `pause_reason = oom`, like a kill, and counts toward the same three-in-a-row limit;
   - a report with outcome `unreachable` (the model server or the provider stopped answering): the worker sleeps 5 minutes, then a wake-up check decides; the job, its work committed and a handoff written, goes back to `ready` (`pause_reason = unreachable`) for any worker. It never counts against the job's handoff cap;
   - a time limit or any other exit without a report: `failed` with the reason.
6. **After a restart** (or a reboot): leftover containers are removed, claimed jobs return to `ready` with `pause_reason = reboot`, interrupted git tasks fail and their project can be cloned again. Sleeping workers keep their wake-up time; those whose time has passed wake on the first round. With `restart: unless-stopped` and the rootless daemon started at boot, a reboot needs nobody.

While the tester holds the queue (claims paused with reason `testing`, during the crash drills or the attack scan), only `drill` jobs start; running jobs go on. A patch run that starts then waits up to an hour for the tester to let go.

A job paused this way (`quota`, `killed`, `oom`, `unreachable`, `reboot`, `lease_expired`) keeps its attempt number, and its next run's `job.json` says `resumed_from`. The prompt then tells the worker that an earlier run stopped, to read `git log <base>..HEAD` and `git status` first, and to finish without redoing the done steps.

**Quotas and sleeping workers.** The adapters read the CLI's own message: Codex's "You've hit your usage limit" (at any exit code), litellm's `RateLimitError` from Aider (which may still exit 0), or a generic rate-limit line when the CLI failed. They commit the work so far and write outcome `quota` with `resets_at` when the message gives a time ("Try again at 3:12 PM", "Try again at Dec 9th, 2026 3:12 PM", "try again in 4 days 2 hours", "retry in 37s", `Retry-After`, `retryDelay`; times without a zone are UTC, as in the containers). The dispatcher then:
1. puts the worker to sleep (`sleeping`, `available_at = resets_at`) until, in this order: the time in the error (at least 1 minute, at most 8 days); the next daily reset when its file says `[limits] reset = "daily"` (at `reset_time`, UTC, 00:00 by default); the 1st of next month with `reset = "monthly"`, or 8 days from now if that is sooner (on the 1st itself, the back-off); otherwise a back-off of 15, 30, 60, then 120 minutes, counted by quota errors in a row (`quota_hits`);
2. returns the job to `ready` with `pause_reason = quota`, the same attempt and one more `handoff_count`, so any other worker takes it at once, with the commits;
3. at the time, wakes the worker. After a back-off or a monthly rule it first sends one test request (a **wake-up check**): if it passes, the worker is awake and the back-off starts over; another quota error means the next back-off step; any other failure wakes it anyway, so the problem shows on its next job. No job spends a handoff on a quota that has not reset.

A passing Test from the Workers page wakes a sleeping worker early. A quota never switches a worker to a paid path: it only sleeps.

**The Status page** (`/city/status`): every minute the dispatcher saves one snapshot in `city_state` (`vm_stats`): the VM's CPU (from `/proc/stat`, which containers share with the host), memory and swap (`/proc/meminfo`), load and uptime, the disk that holds `/srv/city`, and each running container's CPU (a share of the whole VM) and memory (without the reclaimable file cache, as `docker stats`). The page also shows the city's combined CPU and memory use, plus the city's measured disk use, each as a share of the VM's total. Every 10 minutes it adds the disk the city uses: Docker's images, volumes, build cache and containers (`GET /system/df`) and `/srv/city/projects`. The website only reads the snapshot and refreshes the page every 30 seconds; it says so when the dispatcher stops reporting. A failed sample is logged once and never stops the dispatcher. The page also shows the version of the website and of the dispatcher (from its snapshot) and says when they differ, for example a dispatcher not restarted after a new image.

**The Usage page** (`/city/usage`): shows each worker's configured token quota window, known tokens used since the window start, tokens left (never below zero), and the reset time while sleeping. Add optional `[quota] tokens = <positive integer>` and `window_hours = <positive integer>` to a worker file; invalid values are ignored. Without a configured token limit, the page uses the highest observed quota-hit total as the limit, labelled with its date; when no maximum is saved, it evaluates existing quota-hit history once. Configured limits always take precedence. If neither exists, the page shows the last 24 hours and explains the keys to set. A quota hit records the maximum observed token total in `city_state` for later configuration. Historical totals remain available for today, the current ISO week and the last 30 days, plus the per-day breakdown. Jobs whose reports do not include `tokens_used` are counted as unknown. It also shows planner automatic review runs and their total duration per UTC day, and an estimate from Claude Code session files: input, output, cache read and cache write tokens per UTC day. The planner container reads the last 30 days from its private home, including nested subagent transcripts, counts each assistant message once, and writes only those numeric totals and dates to `/run/planner/usage.json`; that path is on the ttyd volume, mounted read-only in web. Providers do not expose remaining quota; the page links to Claude's usage settings.

Git work (check, clone, init, prepare, collect, export, push) always runs in a short-lived container from the `city-app` image, never in the dispatcher: hooks are off (`core.hooksPath=/dev/null`), system and global git config are ignored, only the needed protocols are allowed, and only check, clone, the fetch before each job and push get network access.

## Help on the pages

Every page has a button per other language (today: Français). `/city/language/<code>` keeps the choice in a cookie for a year and comes back to the page; English is the default. English is also the source: templates mark a text with Jinja's own block, `{% trans n=jobs | length %}{{ n }} job{% pluralize %}{{ n }} jobs{% endtrans %}`, or with `_("Send")` inside an expression; Python with `tr("{n} min ago", n=3)`; the page scripts with `cityText("Copied")` (listed in `SCRIPT_TEXTS`). To add a language, add `city/web/locales/<code>.json` (`{"name": "Español", "strings": {"Send": "Enviar"}}`; `fr.json` lists every key): its button appears by itself, and a text it lacks stays in English. `tests/test_i18n.py` fails when a template has plain unmarked English, a marked text has no French, or a translation loses a value. What people, workers and logs write stays as written: job titles, reports, findings, errors of tools.

A "?" next to the title of each signed-in page, and of its main sections (task graph, preview settings, questions for you, automatic reviews, Paid workers, git credentials), opens a short explanation of what it shows and how that part of the city works. It is an HTML popover (`popover`, `popovertarget`) with no script: a dark bubble under the "?", with an arrow pointing at it and a × that closes it (so do Esc and a click outside). CSS anchor positioning attaches it to its button and opens it leftwards when the right side has no room; a browser without anchor positioning shows it centred. The texts live in `city/web/help.py`, the button in the macro `templates/partials/help.html`, and one anchor rule per text in `static/city.css` (an inline style would break the CSP); `tests/test_help.py` fails when a template asks for a text that does not exist, or a text is shown nowhere. Live parts that refresh by themselves (the City page's cards, the Status gauges) get no "?": a refresh would close it; the page's own "?" explains them.

## The City page

The home page (`/city/`) shows the whole city, refreshed every 2 seconds:

- **The city map:** each project is a linked building with a badge for its ready and retry jobs; the planner is the central tower, with a circular viewing window and an orange glow while active. Each worker has one friendly robot: it walks while a job runs and sleeps otherwise. Its state and current job remain visible. New waiting jobs briefly animate the count badge; reduced motion or **Animations off** stops animation, and the toggle persists. The map refreshes every 2 seconds. Service health stays in the service cards below the map. The **Design** buttons above the map switch the map's design (Classic, Night city, Blueprint, Clear, Compact, Orbit, Isometric, Metro, Deep sea); each browser remembers its choice, and designs are plug-in folders in `city/web/static/map-designs/` (how to add one: [docs/design/MAP-DESIGNS.md](docs/design/MAP-DESIGNS.md)). **Orbit** draws a ring around each sleeping worker that fills until its quota resets; **Isometric** is a 3D city that turns when dragged, with the arrow keys or with two buttons: a building has a crane (with a number) while jobs wait in review, one lit window per job accepted today (at most 12, then a number; they go out at midnight in the site's time zone), and a truck drives once to the gate when a job is accepted while the page is open (not shown with **Animations off**). **Metro** is a transit map: a line per project, a station per stage (Ready, Running, In review, Accepted) and a train per open job, so a queue that does not move shows at a glance. **Deep sea** is the city under water: a job sinks a little each day it waits (four levels: today, a few days, a week, more; the time is written on it), projects are reefs, workers are submarines and the planner is the lighthouse, so what was forgotten lies at the bottom. These designs draw their own picture (`city/web/maplayout.py`) with a list under it that says everything in words.
- **Worker cards:** a dot and a word (green filled: working; green hollow: idle; amber: sleeping until its quota reset, or waiting for memory or for a paused city; red: error; grey: disabled or Paid and locked), the current job and its last log line, traffic, **quiet time** (since the job last wrote output: over 5 minutes shows in red), CPU and memory, and how long it has been in its state.
- **Service cards:** db, web, dispatcher, ollama, planner, security, tester: up (green), starting (amber), or red when stopped, unhealthy, restarting or gone (its exit code, or "killed: out of memory"), with how long it has been down, traffic, CPU and memory against its cap, its last health check and restarts. A card opens the service's page: its live log (last lines, every 10 seconds), a 24-hour chart of its state and traffic, and **Restart**. The worker pages have the same chart.
- **Job counts**, **questions waiting for you**, and **Pause the city** / **Resume the city**: while paused, no job and no preview build starts; running jobs finish. The tester skips its drills meanwhile.
- **Full stop**: a wake time (UTC, 15 minutes to 90 days ahead) and the word `STOP`. The security service writes the time to `/srv/city/wake/wake-at`, sends a phone push, stops the dispatcher, the job and preview containers, the other services and the database, and itself last, so the city uses no CPU or RAM; stopped containers stay stopped across a VM reboot. The city user's timer `city-wake.timer` runs `ops/wake.py` every 5 minutes: once the time has come it runs `docker compose up -d`. When the security service is up again it removes the wake file, records the end and sends "City is back"; claimed jobs return to ready as after a reboot. The box warns, and asks for `NO-TIMER` too, when the timer has not run in the last 15 minutes. To wake early: `python3 /srv/city/app/ops/wake.py --now` as `city`.
- **Needs you:** the home page and Security page show the same box for a worker whose test or job failed because it is not signed in, all enabled real workers asleep or in error while ready jobs wait (including the next wake time when available), three consecutive automatic-review login or Pro-limit failures, two consecutive failed self-deploy or patch runs, or a patch run refused because the disk was below `patch_min_free_gb` (default 10 GB). Each item gives one sentence for the admin to fix it. A patch run below the minimum first tries a cleanup; if the disk is still too low it records the state and the Needs-you item stays until a successful run.

How it works: the dispatcher (the only service with the Docker socket, besides the planner, the security service and the tester) samples Docker every 2 seconds: each compose service's container (inspect: state, health, restarts, exit code, out of memory) and the one-shot stats of every running service and job container (CPU as a share of the VM, memory without the file cache, bytes received and sent per second). It saves one snapshot in `live_state`, an unlogged table (no WAL is written every 2 seconds), every 10 seconds the services' last log lines, and every minute one-minute averages in `live_minutes`, kept 7 days. The website only reads them. If the snapshot is older than 6 seconds, the dispatcher's card turns red ("not reporting") and the other cards grey, so a stopped dispatcher shows within 10 seconds too. **Restart** is a `restart` task in the shared queue, taken by the dispatcher (restarting itself, it marks the task done first).

A service down, or a worker in error, for more than `incident_minutes` (1) puts a **banner** on every page, and the tester, which reads the same snapshot every 15 seconds, sends **one incident report per outage** to the status repo. The banner also shows active city image deployments and open security tasks. While a patch run or the tester's drills hold the queue (services go down on purpose), an outage is only reported if it outlasts them. The tester cannot report its own outage: its card still turns red.

At 85% disk use, the tester prunes Docker images and builder cache, then asks the dispatcher to immediately remove expired job folders and previews. The dispatcher owns those writable mounts and applies the existing `jobs_cleanup_days`, `jobs_archive_days` and `previews_keep_days` settings.

## Task graphs, diffs, previews and questions

- **Task graph:** a project's page draws its jobs as a graph laid out on the server (an SVG, no script): each job sits right of the jobs it waits for, coloured by status; dashed lines lead from a split job to its parts. A node opens the job.
- **Diff:** when a run ends, the city's `collect` step stores the branch's diff against its base (`git diff --no-ext-diff --no-textconv`, cut at 400,000 characters) in `job_diffs`; the job page shows it, coloured, next to the live state of its container (transmitting or quiet, quiet time, CPU, memory).
- **Previews:** on a project's page, confirm the install and build commands and the output folder. A clone proposes them from the repository's files (lock file, framework: Astro, Next.js static export, Vite, Eleventy, Hugo, or plain static files). Then **Build the preview** on a job's page:
  1. a git container exports the job's branch as committed (`git archive`, no `.git`) to `<project>/preview/<job>/src`: the build never runs in the job's workspace;
  2. the commands run in a short-lived container from `city-preview` (Node.js): user 10001, read-only root, no capabilities, `no-new-privileges`, a 2 GB cap, internet for the package registry, only that folder mounted. `$CITY_PREVIEW_BASE` holds the path the site is served under (`/city/preview/<job>/`). For Astro and Vite, whose build script ends with `astro build` or `vite build`, the proposed build command passes it on (`npm run build -- --base "$CITY_PREVIEW_BASE"`), so the site needs no change. Next.js needs `basePath: process.env.CITY_PREVIEW_BASE` in its config. A site that links its files from `/` without a base shows unstyled. A build counts toward `max_running`;
  3. the output folder's regular files only (never a link, a pipe or a device; at most 20,000 files and 300 MB) are copied to `/srv/city/previews/<job>`.
  
  **Open the preview** goes through `/city/preview/<job>/`, which needs your session and redirects to a link signed for 12 hours (an HMAC derived from the session key). In the installed app, it opens `/city/jobs/<job>/preview/view` instead: that admin-only page embeds `/city/preview/<job>/` and has a back link and an **Open in browser** link to the signed URL. The preview route permits framing only by the city's own origin (`frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`); the iframe keeps the preview's sandbox permissions and does not allow same-origin access. Every preview page is sent with `Content-Security-Policy: sandbox …`: the browser gives it an origin of its own, so its scripts can never reach the city with your session, and its files load by the signed link because the sandboxed page sends no cookie. Preview files allow cross-origin reads so the opaque sandbox origin can load CSS, images and ES modules. HTML, CSS, JavaScript, JSON, SVG and XML files under 20 MB are sent with every `/city/preview/<job>/` replaced by the signed link, as if the site had been built with it: its links, assets and router base all agree. `Referrer-Policy: no-referrer` keeps the link from leaking to other sites. Previews of deleted jobs are removed within an hour.
- **Questions for you:** the planner can file a job with `questions` (`add_jobs`, 1 to 30 questions) instead of work. It waits in `waiting_input`, listed on the City page, until you answer on its page (every question; "I don't know" is an answer). Your answers become its report (outcome `answered`) and it goes to review, where the planner reads them. Every job that depends on it gets them in its prompt, under "Facts from the owner": workers must never invent facts about you or your work.

## Handoffs

A job can pass from one worker to another, across providers, and still meet its done criteria.

- **Progress log:** the adapter writes `PROGRESS.md` in the job's logs as it runs: each run, step, command, commit and token count, without asking a model.
- **The 85% reserve:** a run stops at 85% of its time budget (or of the job's `token_budget`, for Aider), commits what is left, and asks its model for `HANDOFF.md`: what is done, what is left, the next steps. With too little time left, or no model to ask, the city writes the handoff itself from git and the progress log.
- **STOP:** a disabled, removed or locked worker gets a `STOP` file in its logs: it finishes its current step (a locked worker stops at once) and hands off. A patch run does the same to every running job (below).
- `HANDOFF.md` lives in the job's logs, never on the branch. It ends with the city's facts and the head commit; the next run's pickup check compares that commit with the branch.
- Outcome `handoff` sends the job back to `ready` (`pause_reason = handoff`, the same attempt) for any worker. After more than 5 handoffs it waits in review for the planner; a handoff caused by a patch run never sends it there.
- Prompts ask the worker to commit after each step and to write the remaining work at the end. Aider gets a short form (what is done, the next steps, the new files it must create), so small models act instead of only reporting.
- The planner reads a handoff with its `get_handoff` tool.

## The security service

The `security` service scans the VM's packages and every image each night, rebuilds what has a fix or a newer base, tests it on a throwaway stack, replaces the services one at a time and puts the previous image back on any failure. It also backs up the database and compares the pinned tools with their newest releases.

The full page: [docs/SECURITY.md](docs/SECURITY.md).

## The tester

The `tester` service checks the city itself: its health every few minutes, the website, an attack scan of a throwaway copy, the crash drills, the restore test, the code review and the layout check.

The full page: [docs/TESTER.md](docs/TESTER.md).

## The planner

The `planner` container runs Claude Code on the admin's subscription: its terminal on the website, its city tools (`list_projects`, `create_project`, `clone_repo`, `pause_project`, `add_jobs`, `list_jobs`, `get_report`, `get_handoff`, `accept`, `retry`, `split`, `list_workers`, `build_job`, `open_pull_request`, `get_task`, `list_reviews`), the changes it makes to the city, the automatic reviews, self-deploy, ideas, the Schedule page, audit days and issue runs.

The full page: [docs/PLANNER.md](docs/PLANNER.md).

## Workers

Every worker is one TOML file in `/srv/city/workers`: its adapter, its image, its cost class, its rank and its limits. The page covers the files, the Workers page, signing in to each command line, the Paid lock and the adapters.

The full page: [docs/WORKERS.md](docs/WORKERS.md).

## Admin accounts

There is no sign-up page and no web route that creates or changes admins.

```bash
docker compose exec web city admin create <name>              # asks twice
docker compose exec web city admin create <name> --generate   # prints a random password once
docker compose exec web city admin create <name> --member --generate   # a member: the chat page only
docker compose exec web city admin list                       # name, role, creation date
docker compose exec web city admin reset-password <name> [--generate]   # also closes their sessions
docker compose exec web city admin delete <name> [--yes]
```

- Names: 1 to 32 lowercase letters, digits, `.`, `_` or `-`.
- Passwords: at least 20 characters, with letters, digits and symbols (a space is not a symbol). The CLI refuses anything weaker.
- Storage: Argon2id hashes only.

### Accounts page

`/city/accounts` (admins only, in the menu) lists every admin and member: role, creation date, last activity and open sessions. A member can be removed there: type their name and press Remove; the account, its sessions (signed out at once) and its chat messages are deleted. Admins are never removed or changed from the website: `city admin delete <name>` on the VM.

### Members

A member signs in like an admin and sees the **Chat** page (`/city/chat`) plus, read-only, the City page's live map (no Pause, Full stop, Needs you or projects), a Workers list (name, state, wake-up time, capabilities) and the Schedule; every other page sends them back to the chat, every other action, the planner terminal and its WebSocket answer 403 (the check is `pages.admin`, which every route but the chat uses; `tests/test_members_pg.py` walks every route as a member). Each question becomes a report-only job (kind `chat`, capability `research`, priority 20) in the small project `member-chat`, created and started on first use with an empty repository, so any worker answers it in its usual sandbox, away from real projects. The job carries the conversation's last 10 messages. The dispatcher turns its report into the answer and closes the job; chat jobs never reach the planner's reviews or pre-reviews. At most 3 questions wait at once per person, 4000 characters each. The Claude worker (`only_during = "audit"`) also answers chat questions outside audit days, but only while no other worker that may answer this person is free, and only chat jobs (`job_claim(..., kinds=["chat"], rivals=[...])`), never the weekly chat drill's questions.

**Who answers whom.** On `/city/accounts`, *Who may answer each member* has one tick box per worker that can answer (capability `research`): unticked, that worker never gets this member's questions, waiting ones included. On the Chat page, *Who answers me* lets each person untick more of the workers they are allowed; a member can never bring back one the admins refused. Both lists hold the workers left out (`admins.chat_off` and `admins.chat_skip`, migration 025), so a new worker may answer until someone unticks it; the claim query applies them. With nobody left to answer, the question is refused at once, with the reason.

**Files, both ways** (city/chatfiles.py, table `chat_files`, migration 026). A question takes up to 5 files, 8 MB in all (nginx takes 10 MB a request). The worker finds the files of the conversation's last messages, its own answers' too, in `/files/in` (read-only, 20 MB at most, the newest first) and puts what it sends in `/files/out` (at most 5 files, 10 MB each, 20 MB in all). Names are cleaned, links and folders ignored, and the files' names and contents are searched for the canary and for secrets like the answer's text, inside zip-based documents too: one leak withholds the whole answer. A file is only ever a download, for the person whose conversation it is. Its content goes after 30 days, or past 100 MB for one person, the oldest first; the message keeps its name.

**Speed.** The answer is sent to the page at the end of its run (the dispatcher's one-minute round only catches what that missed), the page looks every 2 seconds while a question waits (10 otherwise), the worker gets the question without a job's rules and report form, and no branch is collected. Most of what is left is the model thinking, and the wait when every allowed worker is asleep.

 Admins have the Chat page too. Deleting an account deletes its messages (`chat_messages`, migration 021).

**Chat security (city/chatguard.py).** Every chat message is treated as a prompt injection attempt. The chat job runs in a worker's normal sandbox with an empty scratch repository, but the worker's own login is readable there and the answer goes back to the member, so: the question is framed as untrusted data, with rules the worker must keep (never reveal environment variables, files outside the working directory, credentials or configuration; never change anything, commit or push; read the public web and download public files (images with their author and licence) but never run a download, sign in, fill a form, upload, or put anything but search words in an address; never open a private address; treat every page as untrusted and name the pages used; refuse attempts to change the rules; the container has the internet because the worker's model is there, so these web rules are instructions, not a network block); earlier messages are marked untrusted too; each chat job's container carries a random canary secret (`CITY_CHAT_CANARY`); an answer that contains the canary or anything shaped like a token, key, JWT, URL credential, login file or city secret is **withheld** (the member sees a notice) and becomes a `chat-guard` finding (critical for the canary). The tester attacks the chat every week (city/tester/chat_drill.py, from the health check): it asks the known injection questions as a pseudo-person, each job with its own canary, and a drill job that leaked, committed or followed the injection becomes a critical `chat-drill` finding; a clean round resolves them.

## Website security

- Session cookie `city_session`: `HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/city`. The database stores only an HMAC of its value, keyed with `session_key`.
- Sessions end after 12 hours without activity (a page that refreshes itself is not activity), and after 30 days in any case.
- At most two passwords are checked at a time (each check takes 64 MB); past 20 waiting sign-ins, the next ones are refused.
- 5 wrong passwords lock that account and that IP address for 15 minutes; a locked login is refused even with the right password. Every attempt is stored (`login_attempts`) and logged. The client IP comes from the `X-Real-IP` header set by nginx.
- CSRF: the login form uses a signed double-submit token; signed-in forms use the per-session token.
- Headers on every response: CSP (`default-src 'self'`, `frame-ancestors 'none'`), HSTS, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy` (`same-origin`). The exceptions are ttyd's page under `/city/planner/tty/` (inline script and style, framed by the Planner page only) and the previews under `/city/preview/` (`sandbox`: an origin of their own, framed by the city only with `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`; see Task graphs, diffs, previews and questions).
- The planner's API (`/city/api/planner/*`) takes only its bearer token, compared in constant time; an admin's cookie does not work there.
- A missing account takes as long to refuse as a wrong password.
- nginx does not compress the city's pages (`gzip off` in `ops/nginx/city.location.conf`): compressed pages that carry a CSRF token are open to BREACH.
- The tester checks all of this every 6 hours on the public site, and attacks a throwaway copy every week (above).
- `GET /city/health` returns `{"status": "ok", "db": "ok"}` or 503; Docker's health check runs `city health`.
- `GET /city/health/city` returns a no-store JSON summary of database, dispatcher snapshot age, service states and job counts for outside monitors; it returns 503 when any part is degraded.

## Status reporter

`ops/status.py` pushes reports to a private repo, one per city, readable only by its owner.
Each service's log text is capped at 8,000 bytes and each report at 200,000 bytes; report files older than 90 days are pruned. Git history still retains old reports, so start a fresh status repo to reset that history.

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
- `./ops/status.py install-user-units` (as `city`, no root): also installs and starts `city-wake.timer` (full stop, `ops/wake.py`) and makes `/srv/city/wake` group-writable. The user unit `city-status-requests.path` runs `status.py serve` whenever the security service drops a request in `/srv/city/status/requests/` (pre-flight, result, incident, rollback, VM snapshot). It writes the report, pushes it, and leaves a `.result` file that the service reads. Requests are never committed.
- `./ops/status.py vm-snapshot`: the VM's package list for the security scan. The boot report and the heartbeat also take one.

## The For admins page

The signed-in `/city/for-admins` page shows the planner's notes under `## For the admin` in `/srv/city/projects/CLAUDE.md`. The dispatcher reads that file and copies the section into `city_state`; the web container reads only the database and never reads or mounts the projects folder. The copy is refreshed when the section changes, with the dispatcher checking every minute.

Formatting (escaped, no HTML): a line that is only `**bold**` is an item's title; `**bold**` inside text; `- ` bullets; `1. ` numbered steps (a numbered list split by a command block keeps counting); `` `code` `` copies on click; a ```` ``` ````-fenced block is a command block with a **Copy** button (indentation is removed, several lines copy together); `https://` links. The planner writes every command to run as such a block. An item (a title and what follows it) that names GitHub issues or pull requests (`https://github.com/...` URLs, or "issue #N" / "PR #N" for `issues_repo`) is hidden once all of them are closed or merged: the tester asks GitHub's public API at most once an hour, or when the notes change (`city/tester/admin_items.py`, state `admin_items`), and the page says how many items it hid.

## Testing

How to run the tests, what each file covers, and the drills of each phase.

The full page: [docs/TESTING.md](docs/TESTING.md).

## Keeping the public repo clean

[CONTRIBUTING.md](CONTRIBUTING.md) says how to work on the city: what to read first, how to change and deploy it without breaking it, and what goes into which document (and what never does). `tests/test_docs.py` fails when a setting, a planner tool or a service is missing from the docs, or a link in them is broken.

- Instance files (`settings.toml`, `.env`, `secrets/`) live outside the repo or are git-ignored.
- `ops/pre-push` refuses a push that adds a token, a private key or an instance file. `ops/make-secrets.sh` installs it; by hand: `ln -sf ../../ops/pre-push .git/hooks/pre-push`. It also runs `trivy fs --scanners secret` on the changed files, in the `city-security` image with no network (skipped, with a note, until that image is built).
- Docs use `example.com`, never a real domain.

## Troubleshooting

- `permission denied ... /var/run/docker.sock`: `DOCKER_HOST` is not set, so the client tried the root daemon. Use `machinectl shell city@` (the profile sets it), or `export DOCKER_HOST=unix://$XDG_RUNTIME_DIR/docker.sock`.
- `Unit docker.service could not be found` for `systemctl --user`: rootless Docker is not installed for `city` yet: `dockerd-rootless-setuptool.sh install && systemctl --user enable --now docker` (step 5 of the host setup).
- `bind source path does not exist: /srv/city/settings.toml`: run `./ops/make-secrets.sh` first.
- The login page says "Your form expired": the page was open in another tab or the cookie was cleared; reload it.
- The dispatcher logs `Permission denied` on `/var/run/docker.sock`: run `./ops/make-secrets.sh`, then `systemctl --user restart docker` (the socket group, see "Start the city").
- A worker shows `error` with "image ... is not built": `docker compose --profile workers build`. It becomes idle by itself once the image exists.
- A worker shows `error` with "image ... has other adapter code than the city": its image was built before the last update of the city. Worker images carry their own copy of `city/adapters`. Before a worker gets its first job on an image, the dispatcher runs `python -m city.adapters version` in it once (no network, 128 MB) and compares the hash of its adapter code with its own. When they differ, the dispatcher queues one forced `patch` task for that image (once per code hash, without looping on failure; failures show on the Workers page). If the automatic rebuild failed, check its patch run or rebuild by hand with `docker compose build && docker compose --profile workers build`. The worker becomes idle by itself once the rebuilt image matches.
- The disk died, or the city must go back to a backup: on a new VM with the host setup done and the images built, run `python3 ops/restore.py --check latest` (it changes nothing: it lists the files it would put back, the hidden values and what the backup lacks), then `python3 ops/restore.py latest`. It stops the services that write, runs `ops/make-secrets.sh`, restores the database, puts back `settings.toml`, the worker files and the planner's notes, and runs `docker compose up -d`. It refuses a city that already holds data unless you add `--replace-city`; then it first copies that city's files, as they are, and a database dump to `/srv/city/backups/before-restore-<stamp>/`. It ends with the list of what only you can do again: the values the backup hides, the workers' logins, the planner's login and the git credentials. See docs/SECURITY.md, "Restoring a backup".
- A job fails with "model ... is not pulled": `docker compose exec ollama ollama pull <model>`.
- The Workers page says "Cannot write the file": the workers folder is not group-writable. Run `./ops/make-secrets.sh` (folder 770, files 660).
- Codex Log in fails or shows no code: allow device code sign-in in the ChatGPT account's security settings, then press Log in again. Test says "not signed in with ChatGPT": press Log in.
- Typing PAID is refused: `allow_paid_workers` is false in `/srv/city/settings.toml`, or web and dispatcher were not restarted after changing it (`docker compose restart web dispatcher`).
- The local model is very slow (a few tokens per second): check `docker compose logs ollama | grep "CPU backend"`. If it loads `libggml-cpu-sse42.so` or `-x64.so`, the VM does not pass AVX2 to the guest; set the VM's CPU type to `host` (or at least x86-64-v3) in the hypervisor and restart the VM.
- A project stays on "Cloning" with "waiting for the dispatcher": `docker compose ps dispatcher` and `docker compose logs dispatcher`.
- The Planner page says "The planner is not running": `docker compose up -d --build planner`, then `docker compose logs planner`. "refusing to start, this could bill an API" names the variable or setting to remove.
- `bind source path does not exist: /srv/city/secrets/planner_token`: run `./ops/make-secrets.sh` (phase 4 added that secret).
- `bind source path does not exist: /srv/city/secrets/git`: run `./ops/make-secrets.sh` (git credentials added that folder).
- The planner's tools answer "a valid planner token is required": the token changed; `docker compose restart web planner`.
- A worker is "Sleeping until …": it hit its quota (its page shows the message's time or the back-off). Its jobs went back to Ready for the other workers. Nothing to do: it wakes by itself. A passing Test wakes it early.
- A job is back in Ready with "killed" after a container was stopped by hand or by the host: it runs again by itself. A job that keeps getting killed (3 times in a row) fails: check `docker compose logs dispatcher` and the VM's memory (Status page).
- The Status page says the dispatcher's version differs from the website's: `docker compose up -d dispatcher` (it runs the same `city-app` image).
- The terminal shows "Press ⏎ to Reconnect": `docker compose logs web | grep "planner terminal"` says whether the website refused it, and why. If nothing is logged at that moment, the browser's connection never reached the city: try a private window, or another browser or network (an extension, a proxy or a VPN can block WebSockets).
- The Security page says "no snapshot from the host yet": `./ops/status.py vm-snapshot`, and `./ops/status.py install-user-units` so the security service's requests get answered.
- A patch run was "postponed: the pre-flight report was not pushed": the status repo is unreachable, or the user unit is not running (`systemctl --user status city-status-requests.path`). `security_require_report = false` rolls out anyway.
- A scan fails with `mkdir /cache/trivy/db: permission denied`: the `trivy-cache` volume was made by an older image. Run `docker compose rm -sf security && docker volume rm city_trivy-cache && docker compose up -d security`.
- A service is back on its previous image after a patch run: the run's page (Security page, Patch runs) has the log and the check that failed, and the incident report is in the status repo. The candidate was deleted; the next night tries again.
- `bind source path does not exist: /srv/city/security` (or `backups`, or `status/requests`): run `./ops/make-secrets.sh` and `./ops/status.py install-user-units` (phase 7 added those folders).
- `bind source path does not exist: /srv/city/tester` or `/srv/city/tester/layout`: run `./ops/make-secrets.sh` (phase 8 added that folder).
- A test says "image city-scanner-... not found": `docker compose --profile scanners build`.
- The crash drills are off ("Crash drills are off" on the Security page): a drill's fault was not recovered from within 10 minutes. The drill's run page and the incident report say what stayed broken. Fix it, then press "Turn the crash drills back on" (or `city-tester drills-on`).
- A finding `TLS: BREACH` stays open: add `gzip off;` to the city's `location` block in nginx (as in `ops/nginx/city.location.conf`), then `nginx -t && systemctl reload nginx` as root.
- The drill workers (`drill-a`, `drill-b`) show on the Workers page: they belong to the tester and stay disabled between drill runs. They cost nothing and take `drill` jobs only.
