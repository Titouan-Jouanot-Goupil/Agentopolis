# Working on Agentopolis

This file is for anyone who changes the city: the planner (Claude Code in the `planner` container), a Claude Code session on the VM, or a person.
- Read it all before your first change.
- Reread section 3 before each commit.

The rules that must never break are in [CLAUDE.md](CLAUDE.md). This file says how to work within them.

## 1. Understand the project

### Reading order

1. **[CLAUDE.md](CLAUDE.md):** the seven rules (Python only, everything under `/srv/city`, rootless hardened Docker, nothing that can cost money, a public repo, admins from the CLI only, `127.0.0.1:3032` under `/city`) and the conventions.
2. **[README.md](README.md):** what the city is and how it runs, in one minute.
3. **[README-LARGE.md](README-LARGE.md):** the manual.
   - Read its Status table: what exists, by phase and version.
   - Then read the sections of the parts you will touch.
4. **[PLAN.md](PLAN.md):** the design and its intent. Where the build differs, README-LARGE says so under "Where this differs from PLAN.md". The build wins.
5. **`FEATURE-*.md`** (and `docs/history/`, the finished ones): the logs of complex features, with decisions, measurements, and what worked and what failed. Read the one for the feature you touch.
6. **The tests (`tests/`):** the expected behaviour, one file per phase or feature (`test_phase9_pg.py`, `test_autonomy.py`...). `*_pg.py` files need PostgreSQL.
7. **`git log`:** why things changed. Commit messages give the reason.

### Where the code runs

| Part | Code | Image | Runs |
|---|---|---|---|
| Website, planner API | `city/web/`, `city/records/`, `city/auth/` | `city-app` | service `web` |
| Dispatcher | `city/dispatcher/` (`service.py` is the loop) | `city-app` | service `dispatcher`; the only holder of the Docker socket apart from the planner, security and tester |
| Git work | `city/projects/gittask.py` | `city-app` | short-lived containers started by the dispatcher |
| Workers | `city/adapters/` (standard library only) | `city-worker-aider`, `city-worker-codex`, `city-worker-antigravity`, `city-worker-copilot`, `city-worker-kiro`, `city-worker-grok`, `city-worker-claude` | one short-lived container per job; each image carries its own copy of the adapters |
| Previews, build checks, dependency installs | `city/dispatcher/previews.py`, `deps.py` | `city-preview` (Node.js) | short-lived containers |
| Planner | `city/planner/`, `city/mcp/`, `images/planner/` | `city-planner` | service `planner`; automatic reviews in short-lived containers from the same image |
| Security | `city/security/` | `city-security` | service `security`: scans, nightly rebuilds, patch runs, backups |
| Tester | `city/tester/` | `city-security` | service `tester` |
| Database | `city/migrations/NNN_*.sql`, `city/db.py` | `city-db` | service `db` |
| Host | `ops/` | none | run by the admin, some as root |

### Where the state lives

- **Instance files**, never in the repo: `/srv/city/settings.toml`, `/srv/city/secrets/`, `/srv/city/app/.env`. README-LARGE, "The `/srv/city` folder", lists every folder.
- **The database:** projects, jobs, workers, events, git tasks, previews, automatic reviews, patch and test runs.
- **Docker volumes:** `pgdata`, `ollama` (the model), `planner-home` (the Claude login and conversations), `login-<worker>` (a worker's login), `trivy-cache`.
- **Projects:** `/srv/city/projects/<name>/` holds `repo` (the main clone), `work/<job>` and `logs/<job>`. `/srv/city/projects/CLAUDE.md` holds the planner's notes.

### Things that broke before

- **Worker images carry their own copy of `city/adapters`.** Change the adapters, and every worker image must be rebuilt. Until then the dispatcher gives that worker no job (the adapter code check).
- **The planner image bakes in `city/planner`, `city/mcp` and `images/planner/*`.** Rebuild `city-planner` after changing them. Deploying it restarts the planner's session.
- **Ownership:**
  - Every container runs as `10001:0`. On the VM, its files belong to a subordinate UID (for example 306608) and the `city` group.
  - Containers write with umask 007. `docker exec` starts processes with umask 0000, so set it again.
  - On the VM, git needs `-c safe.directory=...` for those repositories.
- **Contracts with old images:** `job.json`, `report.json` and the `CITY-RESULT {json}` / `CITY-ERROR` lines. Only add fields; never rename or remove one that a running image reads.
- **Migrations:**
  - They are numbered and forward-only: never edit one that was applied.
  - Add each new one to the list in `tests/test_pg.py`.
- **Settings:** every key has a safe default in `city/config.py`, with a range check when it is a number.
- **Mounts:** under `/srv/city` only, plus the rootless socket. `tests/test_city_access.py` checks it.
- **Downloads:**
  - Pin every download and check its SHA-256. Wait a 7-day cool-down before taking a new release.
  - The docker CLI pins are the same in `images/planner/Dockerfile` and `images/security/Dockerfile`: bump both together.
- **Fake secrets in tests:** the pre-push scan refuses strings that look like real secrets. Build them at run time (`"-----BEGIN " + "OPENSSH PRIVATE KEY-----"`).
- **The `city-app` image holds only `city/`, `tests/`, `pyproject.toml`, `README.md` and `LICENSE`.** A patch run runs the suite inside it, with `-x`. A test that reads other repository files (`compose.yaml`, the docs, `images/`, `ops/`) must skip when they are missing, as `test_ops.py`, `test_status_reporter.py`, `test_docs.py` and `test_city_access.py` do, or every deploy of `city-app` is refused.
- **Docker's `/tmp` is `noexec` by default.** A test that runs a script from `tmp_path` fails in the web container: run the script with `sys.executable` instead.

## 2. Change it without breaking it

### Before

- Check `git -C /srv/city/app status` and `git log -3`. Only one of the planner or a Claude Code session on the VM changes `/srv/city/app` at a time.
- Read the docs and the tests of the area.
- Agree on a large change with the admin first.
- For a feature that spans many files or several attempts, keep a `FEATURE-<NAME>.md` log (section 3).

### While

- Change the code and its tests together. Patterns to reuse:
  - `needs_pg` and `pg_dsn` for database tests;
  - `FakeDocker` (in `tests/test_dispatcher.py`) and its subclasses for the dispatcher;
  - the `city` fixture (in `tests/test_phase4_pg.py`) for the website and the planner API.
- Never weaken a safety to make something work: the hardening, the Paid locks, the secret scans, the paid-path refusals.
- Update the docs in the same change (section 3).

### Test

```bash
.venv/bin/python -m pytest -q                       # fast, on the VM; the PostgreSQL tests are skipped
cd /srv/city/app && docker compose run --rm --no-deps -T -v /srv/city/app:/src:ro -w /src \
    -e PYTHONDONTWRITEBYTECODE=1 web python -m pytest -q -p no:cacheprovider   # everything, on the code as it is now
```

The second command works from the planner too: compose warns that secret files "do not exist", which is normal. Every test must pass before a commit.

### Commit

- Bump `version` in `pyproject.toml`: `0.<phase>.<fix>`, so a fix after 0.9.7 is 0.9.8.
- Title: what changed, with the version when it is bumped. Body: why, and what it fixes or allows.
- Read the staged diff for secrets and instance details (section 3, "Never in the repo").

### Deploy

The safe path is the security service's patch run:
```bash
docker compose exec -T security city-security patch --now --force --image <image>
```
- It builds from a clean clone of HEAD, so commit first.
- It tests on a throwaway stack (the whole test suite for `city-app`), replaces the services one at a time, and puts the previous image back on any failure.
- The Security page shows its log. `city-security rollback` undoes the last run.

From the planner, `python3 ops/ship.py <image> [<image> ...]` does the whole routine: it refuses uncommitted changes, runs the full suite in the plain clone, fast-forwards the city's own project (`agentopolis-main`, so the nightly self-deploy keeps its ancestry), then deploys each image in turn, waiting before and after each for the security service's self-update helper and for every service to be healthy. `--no-deploy` stops after the sync (tonight's self-deploy ships it). Give `city-planner` last: it restarts the planner. Never `docker compose up --force-recreate` while a `city-security-update-*` helper runs.

What to rebuild:

| You changed | Rebuild | Restarts |
|---|---|---|
| `city/web`, `city/dispatcher`, `city/records/`, `city/migrations`, `city/projects`, `city/config.py` | `city-app` | web, dispatcher (git containers use it at once) |
| `city/adapters` | `city-worker-codex`, `city-worker-aider`, `city-worker-antigravity`, `city-worker-copilot`, `city-worker-kiro`, `city-worker-grok`, `city-worker-claude` (and `city-app`, which holds the reference copy) | nothing: the next job uses the new image |
| `city/planner`, `city/mcp`, `images/planner/*` | `city-planner` | the planner: its session ends. The planner deploys itself last, after telling the admin |
| `images/preview` | `city-preview` | nothing |
| `city/security`, `city/tester` | `city-security` | security (through a helper), tester |
| `compose.yaml` | `docker compose up -d` from a shell on the VM, never from the planner for itself | the services whose settings changed |

- **Fast path, from a shell on the VM:** `docker compose build && docker compose --profile workers build && docker compose up -d`.
- **Before anything restarts:** check that no job is running (`claimed`) and that the admin is not using the planner.

### Check it live

- Run `docker compose ps`: every service running and healthy.
- Read the logs of what you changed: `docker compose logs --since 10m <service>`.
- Then try the feature itself on the VM, for example with a small job in a practice project, and look at the result.
- When something is wrong, roll back first and fix after: `city-security rollback`, or `git revert` and deploy again.

### Push

- Push only after the tests pass and the live check is done: `git push`.
- The pre-push hook refuses secret and instance files, and runs Trivy's secret scanner.
- The planner's pushes wait for the admin's approval in the terminal.

### Root steps

- Neither the planner nor the `city` user runs anything as root.
- Write a root step into `ops/`: a script, or a snippet like `ops/nginx/city.location.conf`.
- Document it in README-LARGE.
- End your work by listing the commands the admin must run as root.

## 3. Keep the documentation up to date

**A change is not done until the docs describe what the code does now.** Update the docs in the same commit as the code.
- Remove what is no longer true: don't keep it "just in case", and don't comment it out.
- Where two files cover the same thing, they must say the same.

### What goes where

| File | Its job | Put in it | Never put in it |
|---|---|---|---|
| `README.md` | Understand the city and run it in one minute | A 1 to 3 sentence description, the main technologies table, "How to run" (Prod, Dev, Test) with exact commands, and the links | Feature lists, architecture, configuration details, troubleshooting |
| `README-LARGE.md` | The complete manual | The repository layout, the `/srv/city` folder table, setup, the Configuration table (every settings key), one section per part of the city (the long ones have a page of their own: `docs/PLANNER.md`, `docs/WORKERS.md`, `docs/SECURITY.md`, `docs/TESTER.md`, `docs/TESTING.md`, with a summary and a link here), where the build differs from PLAN.md, testing, troubleshooting | Stories of how things were built (they go in commit messages and `FEATURE-*.md`) |
| `CHANGELOG.md` | What each version built; the What's new page is made from it (`city/news.py`) | One row per phase or version, linking its log when there is one | How things work today (the manual) |
| `PLAN.md` | The design and its intent | Changes to the design that the admin decided, dated | Implementation details, or rewrites to match the code: record differences in README-LARGE |
| `CLAUDE.md` | The rules for agents (Claude Code on the VM; the planner reads it before changing the city) | The seven rules, the working conventions, a short layout | Long explanations (link to README-LARGE or this file) |
| `.claude/skills/*/SKILL.md` | The routines of this file as Claude Code skills | The steps, the checks, examples | Instance details; rules that contradict this file |
| `CONTRIBUTING.md` | How to work on the city (this file) | Reading order, safe change, deploy and docs routines, lessons that cost a failure | What a part does (README-LARGE) |
| `images/planner/CLAUDE.md` | The planner's rules, baked into its image | How the planner plans, reviews, builds, opens pull requests and changes the city; its tools | City internals (link to this file) |
| `FEATURE-<NAME>.md` | The log of a complex feature; once shipped, it moves to `docs/history/` with a first line naming the version | The goal, the current state, user decisions, measurements, what worked and what failed, untested ideas | Secrets, instance names |
| `settings.example.toml` | Every setting an admin may change, with its default | Comments of 2 lines at most | Real values; longer explanations (README-LARGE, Configuration) |
| Docstrings and headers of `ops/` scripts | What the file does and why, its contract | What a reader needs before reading the code | History |
| Code comments | Why, when the code cannot say it | The constraint or the lesson | What the next line plainly does |

Not in the repo, on purpose:
- `/srv/city/projects/CLAUDE.md`: the planner's notes on the projects, with instance details.
- The Claude Code memory of the VM's sessions.
- `TESTS_METIERS.md`: the admin's rules for how the city must behave, in their words, each with a check. It is personal and git-ignored, but it lives in `/srv/city/app`, so the planner reads it too. Read the areas you touch before a change, run their checks after it, and record each new rule the admin states (the `city-tests-metiers` skill).

### The repo's skills

`.claude/skills/` holds Claude Code skills that turn these routines into steps:
- `city-readme`: the two READMEs;
- `city-settings-files`: settings, `.env` and secrets;
- `city-feature-log`: `FEATURE-*.md`;
- `city-tests-metiers`: `TESTS_METIERS.md`.

Claude Code sessions in `/srv/city/app` load them, and the planner gets a copy at each start. When you change a rule in this file, change the skill that repeats it in the same commit. Each skill's `evals/` folder holds test cases (`claude plugin eval`).

### What to update when you change something

| You add or change | Update |
|---|---|
| A setting | `city/config.py` (default, range check), `settings.example.toml` (when an admin may change it), the Configuration table in README-LARGE. `tests/test_docs.py` fails when a key is missing from the table |
| A worker-file key | `city/workers/files.py` (default and validation), the Add/Edit forms, docs/WORKERS.md, and `ops/workers/*.toml` examples |
| A file or module | The repository layout in README-LARGE, and the short layout in CLAUDE.md for a new folder |
| A folder under `/srv/city` | `ops/make-secrets.sh`, the `/srv/city` folder table, the compose mounts |
| A secret | `ops/make-secrets.sh`, the compose `secrets:`, the secrets row of the folder table |
| A service, image or container kind | `compose.yaml` (with a comment), README-LARGE (layout and its section), the rebuild table above |
| A long or branching function | `python3 ops/code_health.py`: `tests/test_code_health.py` refuses a more tangled city than [AUDIT.md](AUDIT.md) measured |
| A planner tool | `city/mcp/server.py`, `images/planner/CLAUDE.md` (the tools list and when to use it), docs/PLANNER.md. `tests/test_docs.py` checks both lists |
| A text on the website | Mark it with `{% trans %}...{% endtrans %}` or `_("...")` (template), `tr("...")` (Python) or `cityText("...")` (script) and add its French to `city/web/locales/fr.json` |
| A page, button or API route | The manual's section of that page (README-LARGE, or the page in `docs/` that holds it) |
| A phase or a version | `pyproject.toml`, a row in CHANGELOG.md, README.md only if its one-paragraph summary changes |
| A root step | `ops/`, README-LARGE (setup or troubleshooting), the list for the admin |
| A decision of the admin | CLAUDE.md if it is a rule, PLAN.md if it changes the design, README-LARGE for the behaviour |
| A known failure with a clear symptom | README-LARGE, Troubleshooting: the symptom, then the fix |

### Never in the repo

The repository is public. These never go into any committed file, not even an example or a test:
- secrets, tokens, keys, passwords, and fake ones that look real;
- real domain names (write `example.com`), IP addresses, email addresses;
- instance settings, names of the instance's projects or private repositories, account details;
- a person's pronouns that they never gave.

The pre-push hook catches secret patterns and instance files. It cannot catch a domain or a project name: read your diff.

### How to write

- Short sentences, plain words, facts. Say what it does and why. No marketing words.
- Only commands and names that exist: check them in the code.
- A number says where it was measured ("on a Next.js 16 site with 365 packages").
- English, in the voice of the existing docs. Write instructions in the imperative.

### Before each commit: the docs check

1. Grep the docs for each name you changed (settings keys, files, commands, tools). Fix or remove every stale mention.
2. Does README-LARGE describe the new behaviour, and only that? Do README.md and README-LARGE.md still agree?
3. Run `tests/test_docs.py` (it is in the suite): it checks the Configuration table, the example settings, the planner tool lists, the services and the links between the docs.
4. Read the staged diff for anything in "Never in the repo".

## Workers

Adding a new kind of worker, or bumping a worker CLI's version: follow [docs/ADDING-A-WORKER.md](docs/ADDING-A-WORKER.md).
