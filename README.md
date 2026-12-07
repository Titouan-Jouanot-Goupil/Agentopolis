# Agentopolis

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel, using only free tiers and an existing Claude Pro subscription. It is driven from one website, runs entirely in rootless Docker on one Debian VM, and anyone can start their own city from this repo. **Status: phase 9 of 10** (projects cloned from a URL, jobs, a dispatcher that runs each job in its own container, a Workers page to add, test, log in and remove workers in seconds, cost badges and a three-lock Paid guard, a free local-model worker, a Codex worker on a free ChatGPT login, and the planner: Claude Code on your Pro login in a terminal on the website, writing, accepting and retrying jobs through the city's MCP tools; a Status page with the VM's CPU, memory and disk, and what the city uses; workers that hit a quota sleep until it resets while their job goes to another worker at once, and a killed container or a reboot never loses a job; handoffs: a run that uses 85% of its budget, or whose worker is disabled, commits its work and leaves a HANDOFF.md, and the next worker, on any model, picks the job up from it and the city's progress log; a security service that scans the VM and every image with Trivy, rebuilds outdated images at night, tests them on a throwaway stack, rolls them out one service at a time and puts the previous image back on any failure, backs up the database, and lists new releases of the pinned tools on a Security page; a tester that checks the city's health every 15 minutes and its website every 6 hours, scans the live site passively, attacks a throwaway copy every week, runs crash drills on the city's own containers, restores the latest backup and reviews the code, and reports what it finds; a live City page: every service and worker with its state, traffic and quiet time refreshed every 2 seconds, the circle of workers around the planner, a banner and an incident report when something stays down, Pause the city and Restart a service, task graphs, each job's diff, sandboxed previews of each job's version of a site, and questions that wait for your answers before any worker writes facts about you; dependencies installed once per lockfile and mounted read-only, so workers build their work without downloading anything and each job gets a build check; the planner reviewing by itself when jobs reach review, and pull requests the city opens for it with the project's key, which the planner never holds; and a city that improves itself: the planner changes, tests, deploys and pushes the city's own code, inside the city user's rootless Docker, isolated from the rest of the VM).

## Technologies

| Category | Technology |
|---|---|
| Language | Python 3.13 |
| Framework | FastAPI, Uvicorn, Jinja, htmx |
| Database | PostgreSQL 18 |
| Planner | Claude Code (Pro login only) in tmux, served by ttyd through the website; the city MCP server |
| Workers | Aider with a local model served by Ollama (CPU only); Codex CLI with a free ChatGPT login |
| Security | Trivy; nightly rebuilds, rollouts and rollbacks through Docker Compose |
| Tester | testssl.sh, ZAP, Nuclei, crash drills on the city's own containers |
| Runtime | Docker Engine with Compose, rootless |
| Front door | nginx with SSL, the city on `127.0.0.1:3032` under `/city` |

## How to run

### Prod: start your own city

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

To update the city later, as city: `git pull && docker compose build && docker compose --profile workers build && docker compose up -d`. Worker images carry their own copy of the adapters: a worker whose image is older than the city takes no job until it is rebuilt.

Then add `ops/nginx/city.location.conf` to your nginx server block, run `nginx -t && systemctl reload nginx` as root, and open `https://example.com/city/` (with your own domain). Add more workers on the Workers page: Codex needs one Log in with a free ChatGPT account. Open the Planner page and sign in to Claude Code with your Pro account; keep "extra usage" off in claude.ai so nothing is billed beyond Pro.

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

Full documentation: [README-LARGE.md](README-LARGE.md). Design: [PLAN.md](PLAN.md). License: [MIT](LICENSE).
