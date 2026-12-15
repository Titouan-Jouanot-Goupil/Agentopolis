# Agentopolis

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel, using only free tiers and an existing Claude Pro subscription. A planner (Claude Code on your Pro login) plans the jobs, free workers (a local model, Codex on a free ChatGPT login) run them in sandboxed containers, and the city builds, reviews and merges their work, opens pull requests, patches and tests itself, and can change its own code. It is driven from one website, runs entirely in rootless Docker on one Debian VM, and anyone can start their own city from this repo (**status: phase 9 of 10**, each phase in [README-LARGE.md](README-LARGE.md#status)).

## Technologies

| Category | Technology |
|---|---|
| Language | Python 3.13 |
| Framework | FastAPI, Uvicorn, Jinja, htmx |
| Database | PostgreSQL 18 |
| Planner | Claude Code (Pro login only) in tmux, served by ttyd through the website; the city MCP server |
| Workers | Aider with a local model served by Ollama (CPU only); Codex CLI with a free ChatGPT login; Antigravity CLI with a free Google login (needs a CPU with PCLMUL and AVX2); GitHub Copilot CLI with a Copilot Free login; Kiro CLI with a free AWS Builder ID; Grok CLI with a free Grok account |
| Security | Trivy; nightly rebuilds, rollouts and rollbacks through Docker Compose |
| Tester | testssl.sh, ZAP, Nuclei, crash drills on the city's own containers |
| Runtime | Docker Engine with Compose, rootless |
| Front door | nginx with SSL, the city on `127.0.0.1:3032` under `/city` |

## How to run

### Prod: start your own city

Windows 11 with WSL2: [installation guide](ops/WINDOWS.md).

On a Debian 13 VM, with nginx and an SSL certificate for your domain already in place:

```bash
# as root
git clone https://github.com/Titouan-Jouanot-Goupil/Agentopolis.git /srv/city/app
/srv/city/app/ops/install-host.sh                  # Docker, the city user, rootless Docker, upgrades, swap, status units

# as city (machinectl shell city@)
cd /srv/city/app
./ops/make-secrets.sh                              # secrets, settings, folders and worker files in /srv/city
systemctl --user restart docker                    # applies the socket group set by make-secrets.sh
./ops/status.py init git@github.com:<you>/<city-name>-status.git   # add the printed deploy key, with write access
./ops/status.py test
./ops/status.py install-user-units                 # answers the security service's report requests
docker compose --profile workers build             # worker images and the preview image
docker compose --profile scanners build            # the tester's scanners
docker compose up -d --build
docker compose exec ollama ollama pull qwen2.5-coder:3b   # the local worker's model, once
docker compose exec web city admin create <your-name> --generate
```

Then add `ops/nginx/city.location.conf` to your nginx server block, run `nginx -t && systemctl reload nginx` as root, and open `https://example.com/city/` (with your own domain). Add more workers on the Workers page: Codex needs one Log in with a free ChatGPT account, Antigravity one with a free Google account. Open the Planner page and sign in to Claude Code with your Pro account; keep "extra usage" off in claude.ai so nothing is billed beyond Pro.

### Phone app

The city website is an installable free web app on Android and iPhone. Open the same city address in your phone browser; on Android choose **Install app**, or in iPhone Safari choose **Share → Add to Home Screen**. It opens at the City page and keeps its pages live; offline, it shows a short reconnect message.

To update the city later, as city: `git pull && ./ops/make-secrets.sh && docker compose build && docker compose --profile workers build && docker compose up -d`. Worker images carry their own copy of the adapters: a worker whose image is older than the city takes no job until it is rebuilt.

On the Security page, use **Phone notifications → Enable** to allow Web Push, then **Send test** to check it. Notifications are limited to security alerts (sensitive settings changes and failed patch runs) and worker quota hits. On iPhone, add the app to the Home Screen first; Web Push requires iOS 16.4 or later.

### Dev

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
docker compose up -d --build && docker compose logs -f web
```

### Test

```bash
docker compose run --rm web pytest             # includes the PostgreSQL tests
.venv/bin/python -m pytest                     # without a database: those tests are skipped
```

Full documentation: [README-LARGE.md](README-LARGE.md). Working on the city (for people and agents): [CONTRIBUTING.md](CONTRIBUTING.md). Design: [PLAN.md](PLAN.md). License: [MIT](LICENSE).
