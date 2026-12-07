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

- Read [CONTRIBUTING.md](CONTRIBUTING.md) before changing the city. It covers what to read first, how to change, test and deploy without breaking anything, and what goes into which doc. A change is not done until the docs match it.

- Run the tests before each commit: `docker compose run --rm web pytest`, or `python -m pytest` in a venv under `/srv/city`.
- Before pushing, check that no secret or instance detail is in the diff.
- End each phase by listing the commands the user must run as root.

## Repo layout (approved 2026-12-06, updated 2026-12-07)

The full listing, file by file, is in README-LARGE.md, "Repository layout". In short:

```
pyproject.toml   one package "city"; console scripts city, city-security, city-tester
Dockerfile       python:3.13-slim, non-root: web, dispatcher, git containers
compose.yaml     db, web, dispatcher, ollama, planner, security, tester (+ worker, preview, scanner images: build only)
city/            cli, config, db (+ migrations/), records, version, auth/, web/, dispatcher/ (service, docker, deps,
                 previews, live, quota, stats), workers/, projects/ (urls, gittask, credentials), adapters/ (stdlib,
                 in worker images), planner/ (stdlib: start, session, health, idle, review), mcp/ (stdlib), security/, tester/
images/          db, ollama, planner, security, worker-aider, worker-codex, preview, scanners/
ops/             install-host.sh (root), make-secrets.sh, status.py, secretscan.py, pre-push, systemd/, nginx/, workers/
tests/           pytest
```

The planner (Claude Code in the `planner` container) has full access to the city since 0.9.7 and follows these same
rules: see images/planner/CLAUDE.md, "Changing the city".
