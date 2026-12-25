# The security service

The `security` service (`city-security run`, image `city-security`) keeps the VM and the city's images patched. It drives the rootless Docker socket with the Docker CLI and Compose, and mounts this repo (writable: only a self-deploy or a city update writes there, by fast-forward), `/srv/city/security`, `/srv/city/backups`, `/srv/city/status/requests`, `/srv/city/wake` (full stop) and Trivy's cache volume. Networks: `internal` (database, website) and `egress` (Trivy's database, release checks).

**Every night** at `security_nightly_utc` (03:30 UTC):

1. **Scan.** Trivy updates its database, then scans the VM and each image `compose.yaml` builds (`city-app`, `city-db`, `city-ollama`, `city-planner`, `city-worker-aider`, `city-worker-codex`, `city-worker-antigravity`, `city-worker-copilot`, `city-worker-kiro`, `city-worker-grok`, `city-preview`, `city-security` and the three scanner images). The VM's packages come from a copy made by the status reporter on the host (`ops/status.py vm-snapshot`: `etc/os-release`, `etc/debian_version`, `var/lib/dpkg/status`, and whether a reboot is pending), so no container mounts the VM's own folders. A finding is:
   - **open**: a rebuild can fix it;
   - **pin bump**: in a pinned binary (Codex, Claude Code, Ollama, Trivy...) or a library Aider pins;
   - **waits for pip**: a library bundled in pip;
   - **patched**: gone since the last scan.
2. **Backup.** `pg_dump -Fc` into `/srv/city/backups/city-YYYYMMDD-HHMMSS.dump`. A matching `.files.tar.gz` archive holds `settings.toml`, each direct `workers/*.toml`, `/srv/city/projects/CLAUDE.md` as `planner-notes/CLAUDE.md`, and `/srv/city/app/TESTS_METIERS.md`. Secret-like values in TOML files are saved as `"(hidden)"`. Keep the newest dump of each of the last `security_keep_backups` days, then `security_keep_weekly_backups` older ISO weeks and `security_keep_monthly_backups` older calendar months; each removed dump's archive is removed too.
3. **Release check.** The newest release of each pinned tool (Claude Code, Codex CLI, Aider, ttyd, Ollama, Trivy, Compose, Buildx, ZAP, Nuclei, Copilot, Antigravity, Grok, Kiro, Playwright) and of the Docker daemon, and when its 7-day cool-down ends. This only notifies: the city never edits its own repo. Bump the pin in a Claude Code session, then build.
4. **Patch run** (unless `security_auto_patch = false`):
   1. An image is rebuilt when its base image has a newer build (its layers no longer start with the base's), when it has an open finding with a fixed version, or when forced. Passing `--image NAME` also builds an image that has not been built yet.
   2. The candidate (`<image>:candidate`) is built from a clean clone of the committed `HEAD`, never from the working tree, with `--pull --no-cache`. Every Dockerfile runs `apt-get upgrade`. pip only installs releases older than 7 days (`--uploaded-prior-to P7D`), unless a Critical Python fix needs a newer one now.
   3. Trivy scans the candidate. It is **refused** if it has more Critical and High findings than the running image, and dropped if its packages are the same (unless forced, a newer base, a first build, or a `city/adapters/` rebuild).
   4. **Tests.** `city-app` and `city-db` start on a throwaway stack (`images/security/canary.yaml`, project `city-canary`: its own database on tmpfs, new secrets, no port, no internet, no live data). There they get the smoke tests (health with the database, the `/city` redirect, the login page and its security headers, htmx), and `city-app` also runs the whole test suite. The other images run their tools (`claude --version`, `ollama --version`, `aider --version`...).
   5. A **pre-flight report** goes to the status repo: what will be replaced, the expected downtime, the rollback. If it cannot be pushed within 2 minutes, the run is postponed, unless it carries a Critical fix.
   6. **Job claims pause.** Running jobs get a STOP file and hand off (the run waits up to 10 minutes for them).
   7. **Rollout,** one service at a time, in this order: db, web, dispatcher, ollama, planner, the worker images, then tester and security (they share the `city-security` image). For each service, the running image is tagged `<image>:previous` and the candidate becomes `latest`. Then `docker compose up -d --no-deps <service>` restarts it and the run waits for its health check; the website also gets the smoke tests. On a failure, that service goes back to `:previous`, an incident report is pushed, and the run stops there. The planner is replaced even with a terminal open; its session reopens the last conversation. When `city-app` rolls out from a commit that changed `city/adapters/`, every existing `city-worker-*` image is also rebuilt, tool-checked and updated in the same run right after `city-app` rolls out (worker images replace no running service).
   8. Claims resume and the result report is pushed (a failed service has already sent its incident report). Untagged images are pruned after every run (including failed and refused ones), the build cache is capped at `docker_build_cache_gb` (default 4 GB), and worker/scanner `:previous` images are removed as soon as a newer `:latest` exists (they are only build tools, and two copies of 7 worker images filled the disk); service `:previous` images are kept for rollback; images used by running containers are never removed. The security service replaces itself last, through a helper container running its previous image.

During a run the service probes the website every second and writes any outage in the run's log. The running log and per-image progress are saved at about 5-second intervals, and the run page refreshes them every 5 seconds. The Security page links to an unfinished run even when it started from the CLI or nightly service task. Replacing `web` costs about 10 seconds (12 s on the first real run). Replacing `db` costs about half a minute while PostgreSQL stops, starts and passes its health check (28 s). A candidate that fails its tests never touches the live service, and a service that fails after its rollout goes back to `:previous` within a minute; neither costs the website anything unless the service is `web` or `db`.

**The Security page** (`/city/security`):
- **Phone notifications:** Enable on this page and send a test notification. The app sends security alerts (sensitive settings changes, high findings, failed patch runs), worker quota hits, a release ready to merge, the morning summary and full stops. Any service queues them (table `push_queue`); the website, which has internet, sends them. On iPhone, add the app to the Home Screen first; Web Push requires iOS 16.4 or later. Pushes use the browser's push service and do not require an app store.
- a **Needs you** box with the same admin-only cases and one action sentence for each;
- tester findings for watchdog restarts and disk pressure; a service is restarted once after two unhealthy checks (the planner waits for a third check if its admin session is active), then a red finding stays open and restarts stop if it remains unhealthy for two more checks;
- at 85% disk use, the tester prunes Docker images and builder cache (capped at `docker_build_cache_gb`, default 4 GB), removes worker/scanner `:previous` images that have a newer `:latest`, and asks the dispatcher to immediately clean expired job folders and previews; at 95%, job claims pause, and resume automatically below 90%;
- open findings by severity for the VM and each image, with the Critical and High ones listed (a component's name lists all of its findings), and those patched in the last 7 days;
- the VM's kernel, unattended upgrades and pending reboot;
- patch runs, each with its own page and log;
- backups;
- the releases of the pinned tools and their cool-down;
- a newer Agentopolis release from `city_update_repo`, with the date its 7-day cool-down ends; auto mode applies it only when the checkout is clean and has no commits outside the release history, then starts the normal image patch run;
- settings.toml changes, newest first. The dispatcher reads `/srv/city/settings.toml` at startup and once a minute, records at most 50 changes, and logs a warning for each change. Ordinary settings show changed key names only; keys containing `paid`, `provider` or `cost` show old and new values and are marked as alerts. Secret-like keys (containing `api_key`, `apikey`, `token`, `secret`, `password`, `passwd`, `credential`, `private_key`, or ending in `key`) are alerts too, but their values are never stored or shown: only `(hidden)` when set, nothing when unset. The page also masks entries recorded before 0.9.19. A TOML parse error is also an alert. The dispatcher reports changes only: its loaded settings do not change until it is recreated.

Its buttons are Scan now, Patch now, Back up now, Patch everything now (forced) and Roll back the last patch run (every service of the last successful run back on `:previous`). The website has no Docker socket: each button queues a task, and the security service starts it within seconds.

**From the command line** (each one queues the same task and prints its progress):

```bash
docker compose exec security city-security scan
docker compose exec security city-security backup
docker compose exec security city-security patch [--force] [--image web] [--drill-break web]
docker compose exec security city-security rollback
docker compose exec security city-security releases      # checks now and prints the results
```

`--drill-break IMAGE` is a drill: that image's candidate gets a start command that fails. The throwaway stack or the health check catches it, and the running service stays as it was.

**The VM** patches itself: `unattended-upgrades` (from `install-host.sh`) applies Debian security updates and reboots at 06:30 local time when needed. The Security page shows a pending reboot.

**Restoring a backup:** on an empty `/srv/city` (a new VM after the host setup, the images built), as the `city` user:

```bash
python3 ops/restore.py --check latest     # changes nothing: what it would put back, what the backup lacks
python3 ops/restore.py latest             # restore, then docker compose up -d (--no-start to stop before that)
python3 ops/restore.py --replace-city 20261210-030000   # over a city that holds data
```

`BACKUP` is a dump in `/srv/city/backups`: its path, its stamp or `latest`. The script stops the services that write, runs `ops/make-secrets.sh`, runs `pg_restore` into the database, puts back `settings.toml`, `workers/*.toml` and the planner's notes (`projects/CLAUDE.md`, and `app/TESTS_METIERS.md` when the code folder exists) from the files archive, and starts the city. A city that holds data (an admin-made `settings.toml` or worker file, the planner's notes, rows in the database) is refused unless `--replace-city` is given; then its files, unmasked, and a dump of its database go to `/srv/city/backups/before-restore-<stamp>/` first. The backup hides every secret-like setting as `(hidden)`, and holds no login: the script ends with what only you can do again (type the hidden values, log in each worker and the planner, save the git credentials, put back `secrets/city_push_key`). It prints file and key names, never a value. The code is in `city/security/restore.py`; the weekly restore test (docs/TESTER.md) runs the same file step on an empty throwaway root.
