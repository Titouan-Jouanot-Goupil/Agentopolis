# Agentopolis

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel, using only free tiers and an existing Claude Pro subscription. It is driven from one website, runs entirely in rootless Docker on one Debian VM, and anyone can start their own city from this repo. **Status: phase 1 of 10** (VM setup, admin CLI, login page, status reporter).

## Technologies

| Category | Technology |
|---|---|
| Language | Python 3.13 |
| Framework | FastAPI, Uvicorn, Jinja, htmx |
| Database | PostgreSQL 18 |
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
./ops/make-secrets.sh                              # secrets and settings.toml in /srv/city, outside the repo
./ops/status.py init git@github.com:<you>/<city-name>-status.git   # add the printed deploy key, with write access
./ops/status.py test
docker compose up -d --build
docker compose exec web city admin create <your-name> --generate
```

Then add `ops/nginx/city.location.conf` to your nginx server block, run `nginx -t && systemctl reload nginx` as root, and open `https://example.com/city/` (with your own domain).

### Dev

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
docker compose up -d --build && docker compose logs -f web
```

### Test

```bash
docker compose run --rm web pytest       # includes the PostgreSQL tests
.venv/bin/python -m pytest               # without a database: those tests are skipped
```

Full documentation: [README-LARGE.md](README-LARGE.md). Design: [PLAN.md](PLAN.md). License: [MIT](LICENSE).
