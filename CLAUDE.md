# Agentopolis: rules for Claude Code

PLAN.md is the full design. Build one phase per session, test it on the VM, then commit and push.

## Rules that must never break

1. **Python only.** All city code is Python 3 (FastAPI, Uvicorn, asyncio, Jinja, htmx). Shell is allowed only for thin `ops/` wrappers and Dockerfiles. Third-party CLIs (Claude Code, Codex, Aider, Trivy) run inside their own images. They are tools the city runs, not city code.
2. **Everything under `/srv/city`.** Code, data, secrets, settings, projects, backups, status reports and Docker's own data live under `/srv/city`. Never write anywhere else on the VM. Containers mount only the subfolders of `/srv/city` that they need.
3. **Everything runs in rootless Docker.** Use the `city` user's daemon (`DOCKER_HOST=unix://$XDG_RUNTIME_DIR/docker.sock`), never the root daemon, and start with `docker compose up -d`. Containers are hardened: read-only, `cap_drop: [ALL]`, `no-new-privileges`, a memory limit. Nothing in the city runs as root. Root steps (host setup, nginx, systemd system units) go into `ops/` scripts, and the user runs them. Claude never runs them.
4. **Nothing that can cost money.**
   - Never use an API key for a paid API. Never set or use `ANTHROPIC_API_KEY`. The `claude` adapter refuses to run if it is set.
   - Every worker file must declare `[cost] class = free | included | paid`. A missing or unknown class is treated as `paid`.
   - A `paid` worker never runs unless all three locks are open: `allow_paid_workers = true` with a typed PAID confirmation, `i_accept_charges = true` in the worker's file, and a `monthly_cap_eur` cap.
   - Treat a quota error as "sleep". Never switch to a paid path.
5. **This repo is public.** Commit no secrets, tokens, keys, passwords, real domain names, IP addresses, emails, or instance settings. Write `example.com` in docs and examples. Instance values go in `/srv/city/settings.toml`, `/srv/city/secrets/` and a git-ignored `.env`, all outside the repo. The secrets folder is mode 700; its files are 640 (not 600) because rootless Docker mounts them as root-owned inside containers, and the city's non-root container users read them through group 0. Only `settings.example.toml` is committed.
6. **Admins are created only from the CLI** (`city admin create`). There is no sign-up page and no web route that creates admins. Passwords have at least 20 characters and include letters, digits and symbols. The CLI refuses anything weaker. Store only Argon2 hashes.
7. **Served on `127.0.0.1:3032` under `/city`.** Only the `web` container publishes a port: `127.0.0.1:3032`, never `0.0.0.0`. (PLAN.md says 3031, but another project on this VM already uses 3031. 3032 wins everywhere: compose, settings, nginx snippet, docs.) Every page, API route, asset, WebSocket and cookie lives under the base path `/city`, and `/city` redirects to `/city/`. nginx with SSL is the only way in.

## Working conventions

- Run the tests before each commit: `docker compose run --rm web pytest`, or `python -m pytest` in a venv under `/srv/city`.
- Before pushing, check that no secret or instance detail is in the diff.
- End each phase by listing the commands the user must run as root.

## Repo layout (approved 2026-12-06)

```
pyproject.toml   one package "city"; console scripts city, city-security, city-tester
Dockerfile       python:3.13-slim, non-root, for web and dispatcher
compose.yaml     db + web in phase 1; more services in later phases
settings.example.toml   .gitignore   .dockerignore   README.md   LICENSE (MIT)
city/
  cli.py         city web | city admin create|list|reset-password|delete
  config.py      settings.toml + /run/secrets/*
  db.py          psycopg 3 async pool, numbered SQL migrations in city/migrations/
  auth/          passwords.py (rule + Argon2), sessions.py, throttle.py, csrf.py
  web/           app.py (mounted at base_path), routes/{login,health,projects,jobs,workers,settings,planner,status,api}.py, templates/, static/ (htmx vendored)
  records.py     projects, jobs, workers, events, git tasks, worker tasks, paid confirmation, spend (SQL); the SKIP LOCKED claim
  version.py     the city's version (package version + the image's commit), shown to signed-in admins
  dispatcher/    service.py (the loop), docker.py (Engine API client, hardened container specs), quota.py (when a sleeping worker wakes), stats.py (the Status page's numbers)
  workers/       files.py: worker TOML files, cost classes, the Paid locks, safe writes for the Workers page
  projects/      urls.py (git URL allowlist), gittask.py (git work, run in short-lived containers)
  adapters/      runs inside worker containers, stdlib only: common.py, aider.py, codex.py (modes run | test | login)
  planner/       the planner container's entrypoint, stdlib only (start | session | health)
  mcp/           the city MCP server (stdio), stdlib only, run by Claude Code in the planner
  security/ tester/    later phases
images/          ollama/ (CPU-only Ollama), worker-aider/, worker-codex/ (--profile workers), planner/ (Claude Code, ttyd, managed settings)
ops/             install-host.sh, make-secrets.sh, status.py (stdlib only), systemd/, nginx/city.location.conf, pre-push
tests/           pytest
```
