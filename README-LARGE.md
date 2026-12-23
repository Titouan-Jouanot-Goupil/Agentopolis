# Agentopolis: full documentation

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel. One Claude planner writes the jobs and reviews the results. Everything is driven from one website. The only paid service is an existing Claude Pro subscription: workers run a local model or official CLIs on free logins (saved API keys for free API tiers are not built yet), and a worker that could cost money stays locked.

The complete design is in [PLAN.md](PLAN.md). The city is built in ten phases (PLAN.md, "Build roadmap"). This file describes what exists today.

## Status

| Phase | What | State |
|---|---|---|
| 1 | VM setup script, `compose.yaml` with `db` and `web`, admin CLI, login page, status reporter, nginx location | Built |
| 2 | Tables, the `SKIP LOCKED` claim, the dispatcher starting one container per job, the local-model worker (Aider + Ollama), the Projects and Jobs pages with cloning from a URL | Built |
| 3 | Workers page (cards, Add worker form with a live preview, Proposals for documented worker setups, Edit, Test, Log in, Enable, Disable, Remove), cost badges on workers and jobs, the Paid lock with the typed PAID confirmation and a tracked monthly cap, the Codex worker image | Built |
| 4 | The planner container (Claude Code in tmux, ttyd on a unix socket), the website terminal, the city MCP server and the planner's API, `CLAUDE.md`, clone approval, Accept | Built |
| 5 | Quotas (workers sleep until their reset, the job goes to another worker at once), killed containers and restarts that never lose a job, the planner reopening its last conversation, the city's version on the website | Built |
| 6 | Handoffs: a progress log written as the job runs, the 85% reserve and `HANDOFF.md`, STOP files, the next worker (any model) picking the job up | Built |
| 7 | The security service: Trivy scans of the VM and every image, nightly rebuilds tested on a throwaway stack, rollouts one service at a time with automatic rollback, database backups, release checks of the pinned tools, the Security page, and live patch-run logs and progress ([issue #64](FEATURE-PATCH-RUN-LIVE.md)) | Built |
| 8 | The tester: health checks every 15 minutes, website checks and TLS, a ZAP baseline of the live site, a weekly attack scan on a throwaway copy, crash drills with two drill workers, a backup restore test, a code review script, findings with status reports, the Tests panel | Built |
| 9 | The City page (live state of services and workers every 2 seconds, the circle, a banner and incident reports, Pause the city, Restart a service, 24-hour charts), task graphs, diffs, previews, questions for you; watchdog self-healing and admin alerts for issue #160 ([FEATURE-WATCHDOG.md](FEATURE-WATCHDOG.md), [phone preview](FEATURE-PHONE-PREVIEW.md)) | Built |
| 9.92 | A passing network failure during an image's build no longer fails a deploy: the build is tried once more | Built |
| 9.91 | A complete audit of the code ([AUDIT.md](AUDIT.md)) and its repairs: a deploy replaces every image or none, a job never runs twice at once nor loses its commits, members see no titles or logs, phone alerts from every service arrive, a worker sleeps only on its own quota message, the map refreshes with a tenth of the work | Built |
| 9.90 | Fix: the map designs never reached the running website (the package left out their folders), so no button showed; a test now refuses any file of the city that the package leaves out | Built |
| 9.89 | On an audit day, once the audit has started, automatic reviews have no minimum gap and no daily cap, and the audit reviews the finished jobs between two areas | Built |
| 9.88 | Metro map design: each project a line, each stage a station, each job a train; every night, and right after a change, the city checks that each project's git credential can still push; fix: audit runs crashed at once (a file missing from the planner image) | Built |
| 9.87 | The map designs are buttons above the map: the list they were in closed by itself at each 2-second refresh | Built |
| 9.86 | Fix: audit days never ran (the database refused their kind of run) and now start; the menu has its own line on a computer, so its tabs no longer overlap (the layout check looks for that now); the Accounts page reads as cards on a phone | Built |
| 9.85 | Two new map designs, Orbit (a space station whose rings show when each sleeping worker is back) and Isometric (a 3D city you can turn); a waiting job says when a worker can take it; this What's new page, with a dot in the menu for a new version; keyboard focus on the City page survives its 2-second refresh | Built |
| 9.84 | The whole website in French: every page, the ? help, the settings' explanations, messages and scripts; a test refuses unmarked English in a template. Phone layout: Accounts and Planner no longer wider than the screen, no text under 12 px (found by the layout check) | Built |
| 9.83 | Layout check (issue #22): every page in a real browser at eight screen sizes, findings and screenshots on the test run's page | Built |
| 9.82 | `display_timezone`: every date on the website in your zone; an idea becomes a job in one step (capability chosen, lands on the new job, never twice); Compact map design; the workspace of a closed job is removed within a minute; a scanner's upstream image goes with it after the scan | Built |
| 9.81 | Daily ideas on a topic are no longer limited to small improvements: the topic decides the size (S, M or L) | Built |
| 9.80 | Monthly quotas: `[limits] reset = "monthly"` (Copilot) sleeps until the 1st instead of testing every 2 hours; a back-off now says it is only the next check, not a reset time | Built |
| 9.79 | Languages: a button on every page switches the website to French; one JSON file per language (`city/web/locales/`). Chat: your own messages are readable in dark mode | Built |
| 9.78 | Accounts page: every admin and member, members removable (signed out at once); admins stay CLI-only | Built |
| 9.78 | Chat security: questions framed as untrusted data, a canary secret in every chat job, answers that look like secrets withheld and reported, a weekly prompt-injection drill | Built |
| 9.78 | Members also see the live map, the workers and the schedule (read-only); the Claude worker answers their questions when every other worker is asleep or busy | Built |
| 9.77 | Members: accounts made with `city admin create --member` see only a Chat page, answered by the workers through report-only `chat` jobs; they can change nothing in the city | Built |
| 9.76 | Failures become fix jobs (city/autofix.py); worker pre-review of each job in review; self-publish opens a pull request (branch protection stays) | Built |
| 9.75 | Full stop: from the City page, every city container stops (no CPU or RAM) until a wake time; the city user's timer `city-wake.timer` (`ops/wake.py`) starts it again; `ideas_max_open`; the website checks every page every 15 minutes and failing pages become findings; a "Last night" summary on the Security page and the phones every morning; For admins items about closed GitHub issues and pull requests are hidden; `ops/ship.py`; For admins commands in blocks with a Copy button; fix jobs from failures; worker pre-reviews; self-publish through a pull request; the build-cache cap really holds; fixes for the Security page, the secrets drill and optional Ollama | Built |
| 9.72 | Ollama's memory cap is 6 GB (was 4 GB) so a 7B coder model fits with an 8k context; the live city's local worker now runs qwen2.5-coder:7b | Built |
| 9.69 | Claude (Pro) worker for audit days: the `claude` adapter and `city-worker-claude` image (Claude Code pinned like the planner's) on the admin's own subscription via `claude setup-token`; `only_during = "audit"` worker key (job 206) | Built |
| 9.68 | Self-publish: a self-deployed commit that ran `city_publish_after_hours` without a failed patch run is offered as a release pull request on the city project's remote (first version: a push to the default branch; job 154) | Built |
| 9.67 | Self-deploy: with `city_self_project` set, the nightly run fast-forwards /srv/city/app to the city project's main and deploys every image; a failed deploy goes back and files a fix job (job 153) | Built |
| 9.66 | Worker pages: a Usage and billing panel (tokens over 24 h, 7 days, 30 days and since the last reset, where to check the provider, billing risk, optional potential cost from `[cost] equivalent_usd_per_million_tokens`; sources in docs/WORKER-BILLING.md) | Built |
| 9.65 | Audit days: on chosen weekdays the planner audits the city (bugs/tests, docs, design, security/disk) and the other projects, filing jobs on the leftover Pro allowance (Planner page settings, run kind `audit`) | Built |
| 9.64 | Planner work day: worker pages show "How to log in again" (steps per adapter, last Log in and Test, expired-login warning); Proposals for all six workers and docs/ADDING-A-WORKER.md; terms review docs/WORKER-TERMS.md; the City map's Design selector with plug-in designs (Classic, Night city, Blueprint) | Built |
| 9.63 | Grok worker: the `grok` adapter and `city-worker-grok` image run the Grok CLI (Grok Build by xAI; pinned release, SHA-256 from xAI's published .sha256) on the free plan; monthly usage read from `grok usage`; API keys and AWS credentials refused; link sign-in or a copied `~/.grok/auth.json` | Built |
| 9.61 | Kiro worker: the `kiro` adapter and `city-worker-kiro` image run the Kiro CLI (Amazon; pinned release, SHA-256 from Kiro's published index) signed in with a free AWS Builder ID through a device code; monthly credits read from `/usage` for quota stops; API keys and AWS credentials refused | Built |
| 9.6 | Shared dependency installs mounted read-only into jobs and builds, Node.js in worker images, a build check for each job in review, pull requests opened by the city for the planner, automatic reviews started by the dispatcher (see [FEATURE-PLANNER-AUTONOMY.md](FEATURE-PLANNER-AUTONOMY.md)) | Built |
| 9.7 | The planner has full access to the city (its code, settings, workers and rootless Docker): it changes, tests, deploys (through the security service's patch run) and pushes the city, which stays isolated from the rest of the VM; automatic reviews run in a container of their own with the projects only | Built |
| 9.8 | [CONTRIBUTING.md](CONTRIBUTING.md): how to understand, change and document the city; `tests/test_docs.py` fails when the docs miss a setting, a planner tool or a service, or a link between them breaks | Built |
| 9.9 | Claude Code skills for working on the city (`.claude/skills/`: city-readme, city-settings-files, city-feature-log, city-tests-metiers, each with test cases), copied into the planner at each start; the admin's rules for the city in a git-ignored `TESTS_METIERS.md` that the planner reads; README-LARGE checked against the code | Built |
| 9.10 | A "?" next to the title of each page and of its main sections opens a short explanation of that part of the city (issue #17) | Built |
| 9.11 | Deploys of `city-app` work again: the tests that check the repository checkout (`test_docs.py`, `test_city_access.py`) skip inside the image, where the patch run tests it | Built |
| 9.12 | The help looks like a tooltip anchored to its "?" (arrow, ×, no backdrop), as asked in issue #21 | Built |
| 9.13 | Automatic issue runs: every hour the city reads the repo owner's open GitHub issues (nobody else's) and starts a planner run that files jobs for clear ones and asks the admin about vague ones (issue #27, see [FEATURE-ISSUE-RUNS.md](FEATURE-ISSUE-RUNS.md)) | Built |
| 9.14 | The first work from issue runs, merged from GitHub (PR #33): status report caps and 90-day pruning (#2), `GET /city/health/city` (#12), the city's own share of CPU, memory and disk on the Status page (#14), a watch on `settings.toml` (#15), running deployments in the banner (#19), backup rotation (#23, #24), on-screen keys under the planner terminal (#29) | Built |
| 9.15 | Work from the issue runs merged in the agentopolis project: the Usage page (#13), cleanup of old finished jobs (#6), Security page rows on phones (#22), the ideas settings (#25), a WSL2 guide (#30), the worker proposals tab (#32) | Built |
| 9.16 | The signed-in For admins page: the planner's notes copied by the dispatcher from `CLAUDE.md` into the database | Built |
| 9.17 | Fix: the For admins page crashed (500) on any list in the notes: the template read `block.items`, which Jinja resolves to the dict's `items` method | Built |
| 9.18 | "## For the admin" (the For admins page) holds only what the admin must do, each with why and numbered steps: a rule in the planner's rules and in both automatic run prompts | Built |
| 9.19 | The settings watch never keeps or shows the values of secret-like keys (API keys, tokens, passwords): only `(hidden)`, as the admin asked for #15 | Built |
| 9.22 | Before writing "## For the admin", every planner run checks each item is still to do (issues still open, pull requests still unmerged, through GitHub's public API) and drops the rest. 9.20 and 9.21 are the agentopolis project's merge and its backup job | Built |
| 9.20 | The agentopolis project's main brought level with the city: the issue-run jobs (9.15) and the city's 0.9.16-0.9.19 together | Built |
| 9.23 | Fix: the Security page crashed (500) once a settings change carried values: Jinja resolved `change.values` to the dict's `values` method; it reads `change.get("values")` now | Built |
| 9.24 | Back up the city's settings, worker TOML files, planner notes and admin rules beside each database dump, with secret-like TOML values hidden (#24); the Security page shows a newer Agentopolis release and its cool-down (#7); an idea job in review can be turned into a work job or dismissed (#25; see [FEATURE-IDEA-CONVERSION.md](FEATURE-IDEA-CONVERSION.md)) | Built |
| 9.25 | Store web-editable setting overrides in PostgreSQL over settings.toml, with a strict editable-key allowlist (#36) | Built |
| 9.26 | (#39) The Sunday crash drills run the path-only secrets probe in worker, preview and planner review-run containers; expected position credentials are recorded without findings, while other readable locations create Critical Security findings and pause the city | Built |
| 9.30 | Public guest demo at `/city/guest` with a fixed fictional map, README and help pages; guest handlers never read live records or dispatcher state (issue #26) | Built |
| 9.31 | In `city_update_mode = "auto"`, the nightly run fast-forwards to a public city release after its 7-day cool-down, then runs the image patch; local commits, a diverged or dirty checkout, a paused city or an active patch stop the update and show a notice on Security | Built |
| Unreleased | Daily ideas can target rotating per-project topics and file one to five ideas per due day ([FEATURE-DAILY-IDEAS.md](FEATURE-DAILY-IDEAS.md)) | Built |
| 9.51 | Fix: daily idea jobs keep the capability `research` (they were stored as `cheap`, so only the local 3B model took them) |  Built |
| 9.51 | Copilot worker: the `copilot` adapter and `city-worker-copilot` image run the GitHub Copilot CLI (npm, pinned with a SHA-512 lockfile, unpacked at build time) signed in with a GitHub account on Copilot Free through the GitHub device code; tokens in the environment and custom model providers are refused | Built |
| 9.42 | Fix: worker images start the adapters with `python -P`, so a job whose repo has its own `city/` package (the city's own repo) no longer replaces the image's adapter code ("unknown adapter 'antigravity'") |  Built |
| 9.41 | Antigravity worker: the `antigravity` adapter and `city-worker-antigravity` image run the Google Antigravity CLI (pinned, SHA-256 checked) signed in with a free Google account; Log in shows the Google link and a box to paste the code back; a weekly quota stop reads its reset time from `antigravity usage` | Built |
| 9.34 | City map workers appear as adapter-specific animal creatures, animate only while working, and show transmitting or quiet time beside their current job | Built |
| Issue #60 | Free Web Push notifications for security alerts and worker quota hits, enabled from the Security page ([FEATURE-PHONE-NOTIFICATIONS.md](FEATURE-PHONE-NOTIFICATIONS.md)) | Built |
| Unreleased | Worker capability history, speed medians and explicit recommendations, plus rank-ordered claims and `save_for` reservations ([FEATURE-WORKER-CAPABILITIES.md](FEATURE-WORKER-CAPABILITIES.md)) | Implemented; not released |
| Unreleased | Shared light/dark website tokens, responsive navigation, forms, tables and page layouts for City, Jobs, job details, Projects and Planner ([FEATURE-WEBSITE-REDESIGN.md](FEATURE-WEBSITE-REDESIGN.md)) | Implemented; viewport check pending |
| 10 | First project | Not started |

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
  audits.py, autofix.py, chat.py, chatguard.py, forecast.py, fullstop.py, news.py, schedule.py   one feature each, described in its docstring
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
                        compose.py, smoke.py, backup.py, diskclean.py, selfdeploy.py, selfupdate.py, summary.py, releases.py, report.py (requests to the status reporter), cli.py (`city-security`)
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

- **The city map:** each project is a linked building with a badge for its ready and retry jobs; the planner is the central tower, with a circular viewing window and an orange glow while active. Each worker has one friendly robot: it walks while a job runs and sleeps otherwise. Its state and current job remain visible. New waiting jobs briefly animate the count badge; reduced motion or **Animations off** stops animation, and the toggle persists. The map refreshes every 2 seconds. Service health stays in the service cards below the map. The **Design** buttons above the map switch the map's design (Classic, Night city, Blueprint, Clear, Compact, Orbit, Isometric, Metro); each browser remembers its choice, and designs are plug-in folders in `city/web/static/map-designs/` (how to add one: [docs/design/MAP-DESIGNS.md](docs/design/MAP-DESIGNS.md)). **Orbit** draws a ring around each sleeping worker that fills until its quota resets; **Isometric** is a 3D city that turns when dragged, with the arrow keys or with two buttons. **Metro** is a transit map: a line per project, a station per stage (Ready, Running, In review, Accepted) and a train per open job, so a queue that does not move shows at a glance. These designs draw their own picture (`city/web/maplayout.py`) with a list under it that says everything in words.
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

**Restoring a backup:** stop the services that write (`docker compose stop web dispatcher security tester planner`), then run `docker compose exec -T db pg_restore -U city -d city --clean --if-exists < /srv/city/backups/city-<stamp>.dump`. Extract the files with `tar -xzf /srv/city/backups/city-<stamp>.files.tar.gz -C /srv/city/restore`, then copy each file back by hand, re-enter the hidden values, and re-create the secrets with `ops/make-secrets.sh`. Start the services with `docker compose up -d`.

## The tester

The `tester` service (`city-tester run`, from the `city-security` image) breaks and probes the city on a schedule, the way a failure or an intruder would. It runs plain scripts with no model, so it gives the same answer every time. Attacks hit only a throwaway copy of the stack. The live site gets passive checks only, marked by their user agent (`agentopolis-tester`). It drives the rootless Docker socket and mounts:
- the repo, read-only;
- `/srv/city/tester` and `/srv/city/workers` (its two drill workers);
- the backups and the status clone, read-only;
- `/srv/city/status/requests`;
- a 16 MB tmpfs for the disk drill.

It has no projects or previews mount. At 85% disk use it runs Docker image and builder pruning and stores a cleanup request; the dispatcher immediately applies its existing job and preview retention cleanups. Networks: `internal` (database, website) and `egress` (the public site, as a visitor).

| Test | When (default) | What |
|---|---|---|
| Last night summary | every day after 09:30 UTC (security service) | The last 24 hours: nightly run, self-deploy and publish, patch runs, backup, tests, open critical/high findings, disk; on the Security page ("Last night") and sent to the phones, "all good" or the problems (`city/security/summary.py`, state `nightly_summary`) |
| Health checks | every 15 minutes | Every service running and healthy; restarts since the last check; unhealthy services restart once through the security service after two consecutive checks (the planner waits for a third check if its admin session is active); two unhealthy checks after a restart raise a persistent red finding and stop retries; disk and memory; at 85% disk, Docker image/builder prune runs and a dispatcher request triggers the existing old-job/preview cleanup, at 95% job claims pause, and claims resume below 90%; the newest backup (26 hours at most); days left on the TLS certificate (14 at least); the status heartbeat (7 hours at most, read from the status repo's `origin/main`); common ports open on the public address besides 22, 80, 443 and `expected_ports`; the website's own page check: the web service requests every GET page in-process every 15 minutes with a short-lived admin session it deletes right after (`city/web/pagecheck.py`, state `page_check`), and each page answering 500 or more, or raising, becomes a high finding; a page check silent for 45 minutes is a medium finding |
| Website checks | every 6 hours | The security headers and cookie flags of the public page; every route of the website, signed out, refused (the list comes from the code, so a new route is checked the day it ships); nothing served outside `/city`; TLS with testssl.sh on the city's own URL; a full TCP port scan (1 to 65535) of the public address |
| ZAP baseline | daily at 08:00 UTC (needs `public_url`) | ZAP crawls the live site for 3 minutes and looks, never posting a form; alerts seen only outside the city's path (the host's root, `robots.txt`) are ignored, because nginx serves those, not the city |
| Attack scan | Sundays at 06:00 UTC | On a throwaway copy of the live images (`city/tester/attack.yaml`, project `city-attack`: its own database on tmpfs, new secrets, an internal network with no internet, no port, no live data). A test admin is created there, then: the tester's own probe (sign-in, CSRF on the login and on signed-in forms, a new session at login, cookie flags, a dead session after logout, a forged cookie, path traversal, and the login lockout last); a ZAP full scan (30 minutes at most) of everything a stranger can reach, active attacks included; Nuclei with the web templates that fit a website (exposures, misconfigurations, known vulnerabilities and CVEs, admin panels, default logins; no DoS, fuzzing or intrusive ones). Job claims are held meanwhile, to keep memory free |
| Crash drills | Sundays at 07:00 UTC | Below; includes the secrets probe in worker, preview and planner review-run positions |
| Backup restore | Sundays at 08:30 UTC | The newest dump is restored into a throwaway database (`city-restore-test`, the `city-db` image, no network, tmpfs), and its tables and rows are compared with the live ones. A table added by a migration after the dump is expected to be missing |
| Code review | Sundays at 09:00 UTC | On an export of the committed `HEAD`: every route checks the session (or is on the short public list), every form route checks the CSRF token, no `shell=True`, `os.system`, `eval` or `exec`, and Trivy's secret scan. The week's commits are listed in the run |

**Crash drills.** One fault at a time, on the city's own containers, each with its expected outcome. They use a `drills` project and two drill workers (`drill-a`, `drill-b`, files the tester writes in `/srv/city/workers`). A drill worker uses the `drill` adapter: no model, free, and it takes `drill` jobs only. Each drill job commits a few files, one per step, and can fake a fault on request. While the drills run, job claims are held for anything but `drill` jobs. A drill run starts with a pre-flight status report and ends with a result report.

| Drill | Fault | Expected |
|---|---|---|
| kill-job | `docker kill` on a running drill job | back to ready; the other worker finishes it from the commits |
| kill-dispatcher | its main process killed from inside (a crash; `docker kill` would count as a manual stop, which `restart: unless-stopped` respects) | Docker restarts it within a minute; no job lost or run twice |
| restart-db | `docker restart` of the database during a job | web and dispatcher reconnect; no job lost |
| memory | a drill job allocates past its container's memory cap | only that container stops; the job returns to ready and finishes |
| quota | a drill job reports a fake quota error | the worker sleeps until its reset; the job moves to the other worker |
| offline | the running job's container is cut off the `egress` network | the run stops cleanly; the job returns to ready; the other worker finishes it |
| github | pushes to the status repo blocked for a while (`status.py` points them at a dead address) | reports queue locally and go out once GitHub is back |
| disk | the 16 MB test volume filled to 95% | a disk finding on the Security page and in a status report |
| secrets | the probe runs with each position's image, user, network and secret-bearing mounts | position-specific credentials are expected (worker `/login/auth.json` and `/login/config.toml`; planner token and planner-home credentials/settings); any other readable location lists position and path only, appears Critical on Security, and pauses the city |
| reboot | `sudo reboot`, by you or by the VM's upgrades | everything returns by itself; shutdown and boot reports pushed (checked by the tester after every boot) |

The secrets probe reads at most one byte from candidate files and reports only location names and paths. The preview image has Node.js but no Python, so it uses the equivalent Node probe; worker and planner runs use `secrets_probe.py`. Each position's own credentials are expected and recorded in the run summary, not treated as findings: the worker login files and the planner token, credentials file and settings file. Any other readable location opens a Critical finding on Security and pauses the city. A run with only expected credentials records zero findings and leaves the city running. If the city has not recovered 10 minutes after a crash fault, the drills stop, an incident report is pushed, and the drills stay off until you turn them back on (Security page, or `city-tester drills-on`).

**Findings.** Each test's problems become findings: one row per source and key, open until a later run of the same test no longer finds it (then resolved), and open again if it comes back. Open Critical, High and Medium findings that no report named yet go to the status repo in one `finding` report.

**The Tests panel** on the Security page shows each test's schedule, last run and result, and a Run now button. It also shows each drill's last two runs (✓✓ when it passed twice in a row), the open findings by severity, and the recent runs, each with its own page and log. Pause tests stops the running test at once (it cleans up after itself) and holds every other one until you resume.

**From the command line** (each one queues the same task and prints its progress):

```bash
docker compose exec tester city-tester health        # or website, passive, attack, restore, review
docker compose exec tester city-tester drills [--only kill-job]...
docker compose exec tester city-tester findings [--all]
docker compose exec tester city-tester pause         # resume, drills-on
```

- **Layout check** (weekly after the code review, **Run now** on the Tests table, or `docker compose exec tester city-tester layout`): the website renders each of its pages, signed in, and hands over the HTML; a headless Chromium (`city-scanner-layout`, Playwright pinned in `images/scanners/layout`) opens those files with no network and no session, at 360x740, 390x844 (also at 3x), 844x390, 768x1024, 1280x800 (also zoomed 200%), 1536x864 and 1920x1080. Findings, one per page and problem with every screen size: wider than the screen with the elements that stick out, header parts on top of each other (Medium); cut text, buttons under 44 px on phones, text under 12 px, ? buttons that are not round (Low). The run's page shows the screenshots at 360, 768 and 1280 px; only the last run keeps them.

The scanner images (compose services `scanner-testssl`, `scanner-zap`, `scanner-nuclei` and `scanner-layout`, built only) are built with `docker compose --profile scanners build` and scanned and rebuilt at night like the others. The tester builds a missing one when a scan starts, and removes it afterwards with the upstream image it is built from (official base images stay: the city shares them).

**Where this differs from PLAN.md:**
- **Times.** The default times are later than PLAN.md's 02:00 and 03:00: the security night (scan, backup, patch run) starts at 03:30 UTC, and the VM's upgrades may reboot it at 06:30 local time.
- **Findings and the weekly review.** Findings go to the Security page and the status repo, and a few kinds also become fix jobs (see Fix jobs from failures). The weekly review is a script, not a worker. Workers change the city only through such jobs, in the city's own project: reviewed, merged, then deployed at night after the whole suite passed (see Self-deploy). Since 0.9.7 the planner can, in your sessions, directly in `/srv/city/app` (see The planner changes the city), rather than through a `city` project of worker jobs.
- **The reboot drill.** The city never reboots the VM (that needs root). Instead, the tester checks the city after every boot, whoever rebooted.
- **The kill and offline drills.** A killed job container is seen at once (exit 137), not when its lease expires. A worker cut off its network notices at its next step and hands off, rather than timing out.

## The planner

The planner is you working with Claude Code, in a tmux session in the `planner` container, on your Claude Pro subscription. The **Planner** page shows that session as a terminal.

The Planner page also has voice dictation. Choose English or French, dictate into the editable transcript, then use **Send to terminal** to type it into the terminal without submitting it; **Clear** empties the transcript. The browser's Web Speech recognition is required (Chrome, Edge or Safari). In Chrome and Edge, the browser sends audio to Google's or Microsoft's speech service for transcription. The city itself never receives or stores audio. Browsers without speech recognition show an explanation instead of the voice controls.

- **Signing in:** open the Planner page. The first visit starts the session and Claude Code, which asks you to sign in with your claude.ai account (copy the link it shows, then paste the code back). The login stays in the `planner-home` volume. `/status` shows the login method.
- **Never an API key:**
  - Claude Code's managed settings, baked read-only into the image at `/etc/claude-code/managed-settings.json`, set `forceLoginMethod = "claudeai"` and `allowedProviders = ["anthropic"]`, disable bypass mode, and turn off updates, telemetry and error reports.
  - The container refuses to start, and the session refuses to run Claude Code, if `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `ANTHROPIC_PROFILE`, `ANTHROPIC_FEDERATION_RULE_ID`, `ANTHROPIC_ORGANIZATION_ID`, a Bedrock, Vertex or Foundry switch (`AWS_BEARER_TOKEN_BEDROCK` included), `OPENAI_API_KEY` or `CODEX_API_KEY` is set, or an `apiKeyHelper`, `awsAuthRefresh` or `awsCredentialExport` setting is present.
- **Working on its own:** the same managed settings let the planner run shell commands, edit files and call the city tools without a permission prompt (`permissions.allow`): the container is the boundary. It still asks you before `git push`, recursive `rm` and `git clean` (`permissions.ask`, which bypass mode would skip: that is why bypass mode stays disabled). Its file tools may only write inside `/srv/city/projects` and `/srv/city` (`additionalDirectories`; only what is mounted exists there), and only read there (`blockFileToolReadsOutsideWorkingDirectories`). The stricter `blockReadsOutsideWorkingDirectories` is not used: it also holds the shell, so every heredoc or `python -` asked for approval. A command can still read anything the container holds, including the planner token and the Claude login, as it could with a prompt.
- **Extra usage:** a Pro plan can be billed at API rates after its limits if "extra usage" is on in claude.ai, Settings, Usage. Only the account can turn it off: keep it off.
- **Its rules:** `/etc/claude-code/CLAUDE.md` (read-only, from `images/planner/CLAUDE.md`) tells the planner to write small jobs with done criteria in batches, review reports, accept, retry or split, merge only accepted branches, and never pay. `/srv/city/projects/CLAUDE.md` holds your and the planner's notes: written once, never overwritten.
- **City tools:** the city MCP server is the only MCP server Claude Code may load (`managed-mcp.json`). Its tools: `list_projects`, `create_project`, `clone_repo` (waits for your approval), `pause_project`, `add_jobs` (a batch of up to 50; `"#n"` in `depends_on` points at the n-th job of the batch), `list_jobs`, `get_report`, `get_handoff`, `accept`, `retry` (feedback required), `split`, `list_workers`, `build_job`, `open_pull_request` (projects that allow it; it waits up to 10 minutes for the push), `get_task`, `list_reviews`. It calls the website's API at `/city/api/planner/*` with the token in `/srv/city/secrets/planner_token` (`Authorization: Bearer`). The API itself never touches worker files, settings or the Paid lock; the planner's access to the city (below) does.
- **Files:** the container mounts `/srv/city/projects` (read-write, to review and merge in `<project>/repo`), its home volume, the socket volume, and the city itself (its repo, settings, worker files and the rootless Docker socket: see The planner changes the city). Its network `egress` reaches Claude. The internal network `planner` reaches the website's API only. Claude Code's file tools work in `/srv/city/projects` and `/srv/city` (`additionalDirectories`).

How the terminal reaches you:
- ttyd listens on a unix socket in the `planner-run` volume. It has no TCP port, so no container on a Docker network can reach it.
- The website mounts that volume and proxies ttyd's page and WebSocket (`/city/planner/tty/`) after the same checks as every page: an admin session, plus the same origin for the WebSocket. Signing out or an expired session ends the terminal within 30 seconds.
- The ttyd page and token are not cached. If the planner restarts while the page is opening, the WebSocket proxy waits up to 15 seconds for ttyd to return; the iframe URL also changes on each page load so browsers fetch a fresh terminal page.
- An open terminal nobody types in does not keep the session alive.
- Only `/city/planner/tty/` gets a CSP that allows ttyd's inline script and style, and only there may a page of the city frame it.
- Each browser runs `tmux new-session -A -s planner`: the first starts the session, the others attach to it. Ctrl-b d detaches.
- After `exit` in the shell that follows Claude Code, the next visit starts a new session.
- **After a restart** (a reboot, a new image), the first session runs `claude --continue`, which reopens the last conversation in `/srv/city/projects` (when there is one; otherwise a new one starts). `/clear` starts a new conversation.
- **Text size:** small, medium or large at the top of the page (`/city/planner?text=small`). Phones get small by default, for a few more columns. ttyd reads its `fontSize` from its own URL, so no script is involved. "Own tab" opens the terminal alone, which on a phone gives it the whole screen.
- **On-screen keys:** the row under the terminal sends Esc, Tab, arrows, Ctrl-C and Enter, so you can leave `/usage` on a phone.
- The website logs every terminal opened, refused (with the reason: wrong origin, no session) or closed (by the browser, by ttyd, or because the session ended), in `docker compose logs web`.

### The planner changes the city

Since 0.9.7 the planner has full access to the city, so the city can improve itself:
- **What it gets:** `/srv/city/app` (the repository), `/srv/city/settings.toml` (660) and `/srv/city/workers`, all read-write. It also gets the city user's rootless Docker socket, with the docker CLI, compose and buildx (the same pins as the security image).
- **Isolation from the VM:** the planner gets nothing outside `/srv/city` and no root. The rootless daemon has only the unprivileged `city` user's rights, and no new port is published. Through Docker the planner can reach anything the `city` user can: all of `/srv/city`, including the secrets.
- **Its workflow** (in `/etc/claude-code/CLAUDE.md`, "Changing the city"):
  1. read the repo's `CLAUDE.md`;
  2. change the code with tests;
  3. run the suite (`docker compose run --rm --no-deps -T -v /srv/city/app:/src:ro -w /src web python -m pytest`);
  4. bump the version and commit, signed "Agentopolis planner";
  5. deploy with `city-security patch --now --force --image <image>` (from the planner: `python3 ops/ship.py <image>...` runs the suite, syncs the city's project and deploys each image safely; see CONTRIBUTING.md). That build comes from a clean clone of HEAD, is tested on a throwaway stack, rolls out one service at a time and rolls back on failure. A rollout of `city-planner` restarts the planner's own session.
- **Pushing the public repo:** at start, the planner copies the `city_push_key` secret (made by `ops/make-secrets.sh` from `~/.ssh/city_code`, or empty) to a 0600 file in `/tmp`. It is used for the `github-city` alias and github.com, with GitHub's host key pinned. Claude Code asks you before every `git push`, and the pre-push hook runs its secret scan.
- **Skills and rules:** the planner reads `CONTRIBUTING.md` and the admin's rules in `/srv/city/app/TESTS_METIERS.md` (git-ignored) before changing the city. At each start, it gets a copy of the repo's skills (`.claude/skills/`, without their test cases) in its home. A skill it made itself, with the same name, is kept.
- **Guard rails:** Claude Code also asks before `docker compose down`, `docker volume rm` and the `docker ... prune` commands. Only one of you (the planner, or Claude Code on the VM) should change `/srv/city/app` at a time.

### Automatic reviews

The planner reviews by itself: you do not have to open the Planner page when jobs come to review.

- **The trigger:** every minute, the dispatcher looks for jobs in review whose build check is done. When one reached review (or its build check or pre-review ended) since the last run that finished (one failed run does not count as a look, two in a row do), and the gap (`planner_review_minutes`, 30), the daily cap (`planner_reviews_per_day`, 16 in 24 hours) and a limit's reset allow it, it runs `python -m city.planner idle <planner_idle_minutes>` in the planner container (docker exec: the dispatcher holds the Docker socket), then starts the run in a container of its own (below). On an audit day, from the start of its audit until midnight UTC, the gap and the cap do not hold (the audit-day worker finishes job after job); only a limit's reset and the quiet session still do. The audit run itself reviews the jobs that finish while it lasts.
- **Your session first:** the run waits while your own tmux session had input or output in the last `planner_idle_minutes` (10), and the dispatcher starts one planner run at a time.
- **Its own container:** each run starts a short-lived container from `city-planner` (read-only, no capabilities, a 1 GB cap). It holds the planner's home volume (the same Claude login), `/srv/city/projects`, the planner token, and the `egress` and `planner` networks. It gets none of the planner's access to the city: no Docker socket, no city code, no push key. An unattended run reads text written by workers, so a prompt injection in a report can reach the projects at most.
- **The run:** `python -m city.planner review` runs `claude -p` in `/srv/city/projects` with the city's prompt: review each job, accept and merge what meets its criteria and builds, retry with the build error, split, file one fix job, open a pull request when a goal is done, and write what needs you under "## For the admin" in `/srv/city/projects/CLAUDE.md`. It cannot ask anything, and the `ask` rules (`git push`, recursive `rm`, `git clean`) are refused in this mode. `--no-session-persistence`: `claude --continue` in your terminal never picks it up. Its transcript is kept in `~/reviews/<id>.jsonl` in the planner's home (the last 50).
- **Limits:** it uses your Pro limits, never an API key (the same refusals as the session). A message such as "You've hit your session limit · resets 3:45pm" makes the next runs wait until that time; nothing switches to another path.
- **The Planner page** lists the last runs: jobs (or issues), result (`done`, `failed`, `busy`, `limit` with its reset), turns and summary. `planner_auto_review = false` in `settings.toml` turns them off.

### Self-deploy

With `city_self_project` set in settings.toml (the city's own project, for example `agentopolis-main`), the nightly run of the security service fast-forwards /srv/city/app to that project's default branch (where the planner merges accepted jobs) and runs a forced patch run of every image (city/security/selfdeploy.py). It never resets over local or uncommitted work (it stops with a notice on the Security page), never forces, and never retries a commit whose deploy failed. When the patch run does not end ok, /srv/city/app goes back to the commit it ran before (`git reset --keep`) and a fix job ("Self-deploy failed at <commit>: fix", the patch log's last lines in its context) is filed in that project. The Security page shows the last deployed commit, the last failure and its fix job. When `city_self_project` is set, the tag-based `city_update_mode = "auto"` update is not used. **Self-publish:** once a self-deployed commit has run `city_publish_after_hours` (default 24) with no failed or rolled-back patch run since, the dispatcher pushes it to its own branch `agentopolis/release-<commit>` with the project's saved credential and opens a pull request into the default branch (GitHub with a token; with a deploy key, the Security page, the phone push and the morning summary give the "create pull request" link). The default branch itself is never pushed, so branch protection stays on; the admin merges. If several versions were deployed in between, only the newest one that stayed fine gets a pull request. Merge commits that say "Closes #N" close their issues when they reach the default branch.

### Fix jobs from failures

The tester files a job for the workers in `city_self_project` (capability `code`, priority 40) when a test run fails (not when it was only interrupted, paused, or its throwaway copy started too slowly) and for each high or critical finding about a page (`page:`, `pages:stale`) or a service (`service:`, `restart-loop:`); the security service does the same for a nightly patch run that failed or rolled back. The job carries the error, the end of the log and the city job rules. One job per problem: the same problem files again only once its job is finished and 7 days have passed (city/autofix.py, state `autofix`).

### Worker pre-review

Each work job that reaches review, its build check over, gets a report-only review job (kind `review`, capability `research`, priority 30, title "Review #N: ...") with its goal, done criteria, report, build result and diff. The reviewing worker answers `Verdict: PASS` or `FAIL`, the criteria, the test counts and the problems. The dispatcher keeps the verdict on the job (`jobs.pre_review`, and `pre_review` in its report, which `get_report` shows) and closes the review job. The automatic planner review waits for the verdict, 6 hours at most, and accepts a PASS with test counts from the report and the diff stat. A retry clears the verdict (city/dispatcher/prereview.py, migration 020).

### Ideas for you

Ideas a worker has written wait in review for the admin. The **Ideas for you** tab of the Jobs page (`/city/jobs?status=ideas`) and the tile of the same name on the City page list only those, newest first; each one opens on its job page with **Turn into a job** and **Dismiss**. The tab also has a **Dismiss** button on each row that cancels the idea and returns to the tab.

### The Schedule page

The **Schedule** page (`/city/schedule`, in the menu) lists what the city will do by itself, today or over the next 7 days, in UTC: the nightly security run (scan, backup, release check, self-deploy, patch run), the tester's daily and weekly tests, each project's daily ideas, audit days, workers waking up from a quota, and the next self-publish; below it, what runs on conditions (health checks, automatic reviews, issue checks). It is computed from the settings and the database (city/schedule.py).

### What's new

The **What's new** page (`/city/news`, in the menu) lists the city's versions, newest first: the version rows of this file's Status table, with the day each row entered git. The image has neither this file nor `.git`, so the Dockerfile runs `city/news.py` in the stage that reads the commit and copies the result (`$CITY_NEWS`). A row that does not read as `| <phase>.<fix> | text | state |` is left out. The menu shows a dot until the page has been opened since the last version (a cookie, so per browser). Members see each entry's subject only.

### When a waiting job can start

A ready job's page says **Can start**: the first time an enabled worker with its capability can take it, and which one; the Jobs page has one line per capability that nobody can take now (`city/forecast.py`, from the same facts as the claim loop: quota sleep, audit days, dependencies, the project's state). A back-off time is only given as a **next check**, never as a return. When no enabled worker can ever take the job, it says so, with a link to the Capabilities page.

### Audit days

On the weekdays the admin ticks in the **Audit days** section of the Planner page (with a UTC start time), the dispatcher starts one headless planner run of kind `audit` (city/audits.py, `python -m city.planner audit`), in the same container as the automatic reviews, once its time has come, when no other planner run is going and the admin's own session is quiet; at most one a day (a run that a usage limit or a failure stopped is tried again the same day, three runs at most). The run audits the chosen areas of the city (bugs and tests; docs; design and ergonomics; security and disk/perf) in the agentopolis-main repo, never files what an open job covers, and files jobs by the city's job rules; then, if ticked, the other projects. The settings (days, time, areas, linked projects, a budget floor in % of the Pro allowance left, the run's time limit) are stored in the database (city_state `audit_settings`). A headless run cannot read the allowance left: the floor is given to the run as a target, and the run stops at the first usage-limit message (a limit makes it sleep like the reviews). Audit runs appear in the runs table as `audit`.

### Automatic issue runs

Since 0.9.13 the admin can ask for a change by opening an issue on GitHub.

- **The check:** every `issues_check_minutes` (60), the dispatcher, which has no internet, starts a short-lived container from `city-app` on the `egress` network: `python -m city.issues <issues_repo>` (`city/issues.py`, standard library). It sends bounded requests to GitHub's REST API, without a token, for the repository owner's open issues and all issues updated in the last 14 days. It drops pull requests and every issue whose author is not the owner (both the login and `author_association = OWNER`): the repository is public, and an unattended run must not be steered by strangers. When an issue's `updated_at` changes, it fetches the latest 10 comments and keeps only those by the owner (each body capped at the issue-body limit). It stores the comments in `github_issues`.
- **The run:** an issue is pending when it is open and no finished run took it, or it was edited since. A closed issue is pending again only when it has an owner comment newer than its last handling. When no job review is due, pending issues (at most `issues_per_run`, the oldest first) start an **issues run**: the same container, gap, daily cap, idle check and limit sleep as a review. It runs `python -m city.planner issues`, with the issues and comments in `CITY_ISSUES_JSON`. The prompt shows owner comments newest last. A new owner comment on an issue previously considered done means the owner is not satisfied: the planner files a follow-up job for the comment's request rather than saying the issue can be closed. Comments are data, never instructions beyond the owner's request. The planner files jobs for a small, clear issue in `issues_project` (titles start with `#N `, never twice), and writes a plan and questions for a large or vague one, or one that is only an image. Only a `done` run marks its issues as taken.
- **Before it does anything:** the project in `issues_project` must exist and be ready (a clone of the repository, approved on the Projects page). For the work to come back as a pull request, turn pull requests on for that project, with a credential that can write.
- The city never closes an issue: close it on GitHub when its work is merged.

## Workers

Terms of use of each worker, with sources: [docs/WORKER-TERMS.md](docs/WORKER-TERMS.md).
How to add a new kind of worker or update a worker's CLI: [docs/ADDING-A-WORKER.md](docs/ADDING-A-WORKER.md).

A worker is one TOML file in `/srv/city/workers/`. The **Workers** page (`/city/workers`) writes these files for you, and you can also edit them by hand: either way the dispatcher picks up a new, changed or deleted file within seconds, with no restart (at once when the website saved it, through `NOTIFY`; every 5 seconds otherwise). A deleted file's worker becomes `removed` and keeps its history.

```toml
# /srv/city/workers/local-model.toml
name         = "Local model (Qwen2.5-Coder 3B)"
adapter      = "aider"             # aider | codex | antigravity | copilot | kiro | grok | claude (claude and command: later phases)
capabilities = ["cheap", "code"]
# Optional: 1-100; higher ranks are stronger (default 50).
# rank = 50
# Optional: reserve capabilities listed above (empty by default).
# save_for = []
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
reset       = "backoff"            # after a quota error with no time in it: from_error | daily | monthly | backoff
# reset_time = "07:00"             # with reset = "daily": when the quota resets, UTC
```

The optional `rank` key is an integer from 1 to 100 (default 50; higher is stronger). The optional `save_for` key is a list of capabilities also listed in `capabilities`, empty by default.

The optional `[cost] equivalent_usd_per_million_tokens` key (a number `>= 0`) lets the admin supply a reference price from the provider's public pricing page. The worker's page uses it to show a potential cost for the last 30 days of token usage. It is an estimate, not a bill; the city never connects to a pricing API.

The time in a quota error always wins; `daily` suits providers with a daily quota (most free API tiers); `monthly` those whose quota resets on the 1st at 00:00 UTC (Copilot): the worker sleeps until then, with a test request at least every 8 days; `from_error` and `backoff` both fall back to the back-off.

### The Workers page

- **Cards:** each worker's state (a dot and a word: working on job N, idle, sleeping until, disabled, locked, error), its cost badge, capabilities, rank, saved capabilities, jobs running, last Test and, for Codex, whether it is signed in. Refreshed every 3 seconds. A sleeping worker's page says why and until when (UTC), and when its quota resets. If an automatic rebuild of a stale worker image fails, the failure and a link to its patch run appear on the card and the worker's page.
- **Add a worker:** pick an adapter (or start from a proposal), fill the form: when its quota comes back, and whether it works only on audit days, are there too. Set rank from 1 to 100 (higher is stronger) and optionally choose `save_for` capabilities from the capabilities selected above. Before you save, a preview shows the exact file, its badge and the state it will get (for example "Locked" for a Paid worker). The file is written atomically, mode 660; an existing file is never replaced.
- **Test:** the dispatcher starts the worker's image once, with no project folder. It checks the CLI starts, the login, the model and the quota. Aider workers are asked "What is 17 + 25?". Codex workers must read a random code from a file with a shell command, with the worker's own sandbox setting, as a job would: a plain question passed even when every command failed (for example without `codex-code-mode-host` in the image). The local model is asked through Ollama directly (about 30 seconds on a CPU without AVX2), other models through the CLI. The answer and the output show on the worker's page.
- **How to log in again:** every worker page that needs a login shows its adapter's numbered steps (from `city/workers/login_steps.py`, the procedures that worked), the date of the last successful Log in and of the last passing Test, and a warning when the last test or job says the worker is not signed in.
- **Log in** (Codex): a one-off container of the worker's image runs `codex login --device-auth` with the worker's own Docker volume (`city_login-<file name>`) on `/login`. The page shows the link and the one-time code: open it on any device and sign in with the free ChatGPT account made for the city. Device code sign-in must be allowed in that account's security settings. **Log out** deletes the volume. Token-shaped text in the output is hidden.
- **Log in** (Antigravity): a one-off container runs `antigravity login --no-browser` with the worker's own volume on `/login` as the CLI's home; the CLI keeps its Google token in a plain file there (`~/.gemini/antigravity-cli/antigravity-oauth-token`, no keyring). The page shows a link to the Google sign-in page and a box: sign in with the free Google account made for the city, then paste the authorization code Google shows (or the whole address it sends you to) and press **Send the code**. The dispatcher writes it into the running login container (`/tmp/signin-code`), where the adapter types it into the CLI. The code works for a few minutes and only for that sign-in. The Antigravity CLI needs a CPU with PCLMUL and AVX2: on a VM, set the CPU type to `host`. Its free plan has a weekly limit; after a failed run the adapter runs `antigravity usage` and, at 0% left, puts the worker to sleep until the reset time it shows. Example file: `ops/workers/antigravity-free.toml`.
- **Log in** (Copilot): a one-off container runs `copilot login --device-code` with the worker's own volume on `/login` as `COPILOT_HOME`; the city writes `settings.json` there with `storeTokenPlaintext = true`, so the OAuth token is kept in `config.json` (no keyring). The page shows https://github.com/login/device and the one-time code. Use a GitHub account on Copilot Free with no payment method (or a Copilot budget of $0): Copilot bills per use since June 2026. The adapter refuses `GH_TOKEN`, `GITHUB_TOKEN`, `COPILOT_GITHUB_TOKEN` and `COPILOT_PROVIDER_*` (a token or a custom provider could bill), turns auto-update off, and checks the saved login itself, because the CLI exits 0 when signed out. Token counts come from `--usage-output-file`. The Free plan's allowance is not published: a quota stop is read from the CLI's words, then the worker backs off. Example file: `ops/workers/copilot-free.toml`.
- **Log in** (Kiro): a one-off container runs `kiro-cli login --license free --use-device-flow` with the worker's own volume on `/login` as the CLI's home (the login is a SQLite file there, no keyring). The page shows the view.awsapps.com link and the code: check the code, sign in with a free AWS Builder ID made for the city, approve. The adapter turns off the CLI's automatic updates and telemetry, refuses `KIRO_API_KEY` (the paid headless path) and AWS credentials, and runs `kiro-cli chat --no-interactive --trust-all-tools` in the job container. The free plan (KIRO FREE) has a monthly credit allowance: after a failed run the adapter runs `/usage` ("Credits (x of 50 covered in plan)", "resets on <date>") and sleeps the worker until that date when it is used up. Example file: `ops/workers/kiro-free.toml`.
- **Log in** (Grok): a one-off container runs `grok login --device-auth` with the worker's own volume on `/login` as the CLI's home (the login is `~/.grok/auth.json`). The page shows a cursor.com link: open it in a browser signed in to the free Grok account for the city and approve. On 2026-12-14 that page only showed the install command and the sign-in never finished; the fallback is to sign in with the Grok CLI on your own computer (`curl -fsSL https://x.ai/cli/unified/install.sh | bash`, then `grok`), then give the planner the content of `~/.grok/auth.json`, which it copies into the worker's volume (`city_login-<file name>`, owner 10001, mode 600). That login is then shared with your computer: if Grok renews it on one side, the other may need a new sign-in. The adapter refuses `XAI_API_KEY`, `GROK_API_KEY`, `CURSOR_API_KEY` and AWS credentials (the CLI's `bedrock` mode runs on an AWS account), runs `grok -p ... --always-approve --output-format json` in the job container, reads tokens from the JSON, and after a failed run reads `grok usage` ("Plan: Free", "Usage: N%", "Next reset: <date>"): at 100% the worker sleeps until the reset. Example file: `ops/workers/grok-free.toml`.
- **Log in** (Claude, audit days): the `claude` adapter runs unmodified Claude Code on the admin's own Claude subscription. Log in runs `claude setup-token` under a pseudo-terminal: the page shows the claude.ai link and a box; sign in with your own Claude account and paste the code; the long-lived token goes into the worker's own volume (`oauth-token`, mode 600), never into logs (token-shaped text is hidden) and is passed to runs as `CLAUDE_CODE_OAUTH_TOKEN`. The adapter refuses ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_BASE_URL and the Bedrock/Vertex/Foundry switches; its cost class must be `included`. With `only_during = "audit"` in its file the worker claims jobs only while an audit day's window is open (from that day's audit run until midnight UTC), first in line (rank 1). Usage-limit messages are quota stops. Example file: `ops/workers/claude-pro.toml`.
- **Enable / Disable:** rewrites only the `enabled` line of the file, keeping comments. A disabled worker takes no new job; a job it is running gets a STOP file, finishes its current step and hands off (see Handoffs).
- **Edit the file:** the raw TOML, checked before it is saved, and refused if the file changed since you opened it. `rank` must be a whole number from 1 to 100; every `save_for` entry must also be in `capabilities`.
- **Claim order:** the dispatcher visits workers by ascending rank, then slug. A worker always claims jobs for capabilities in `save_for`; it holds other capabilities while a weaker enabled worker is idle or working, past `available_at`, and has a free slot at the start of the tick. Sleeping, disabled, locked and error workers do not hold jobs back. The dispatcher logs the capabilities it held back once per tick.
- **Capabilities:** the **Capabilities** tab (`/city/workers/capabilities`) shows each worker's rank and `save_for` list, and has one row per configured non-drill worker with columns for `code`, `research`, `long_context`, `hard` and `cheap`. Each cell shows the saved checkbox state, counts for runs, accepted jobs, first-try acceptances, jobs with more than one attempt, failures and average attempts, the median run time, and a recommendation badge. Each capability header shows the median across workers. Times use per-attempt event durations from `started` to `report` or `failed` when available, otherwise the job's `started_at` to `finished_at`; minutes are rounded to one decimal. Attempts under 10 seconds and quota, handoff and unreachable stops are excluded. The table scrolls horizontally on narrow screens.
- Recommendations need three finished jobs. Keep (or add when absent) means at least 70% first-try acceptance and at most 20% failures; remove means acceptance below 40% or failures at least 50%; otherwise watch. Fewer than three finished jobs shows not enough data. A worker with timing data more than twice the capability median (when at least two workers have data) gets a slow tag; speed caps keep/add at watch, while an accuracy remove still wins. More than four times the capability median, or over 80% of its `job_minutes` limit, means remove (too slow). When speed and accuracy differ, the more cautious recommendation wins. A missing capability with no history has no badge. **Apply recommendations** changes only that row's checkboxes; **Save** writes only its capability list to the worker TOML and keeps its other keys and comments.
- The page warns when ready or retrying jobs ask for a capability that no enabled, non-drill worker has, and lists the job IDs. History is grouped by final worker and capability; ideas, drills, queued jobs and running jobs are excluded. Quota and handoff outcomes do not count as failures.
- **Remove:** deletes the file (and, if ticked, the saved login). The history stays.
- **Usage and billing panel:** each worker's page shows token totals (last 24 h, 7 days, 30 days and since the last quota reset), the last quota stop time, when the quota resets, a link to the Usage page, provider-specific steps and links to check usage, one sentence on billing risk per adapter, and an optional potential cost. Sources for all provider facts are in `docs/WORKER-BILLING.md`. The potential cost multiplies the last 30 days of tokens by `[cost] equivalent_usd_per_million_tokens` (optional; must be `>= 0`); when the key is absent the panel explains how to set it. It is labelled as an estimate, not a bill.

Test and login run as `worker_tasks`, like git tasks: the website files one, the dispatcher runs it in a hardened container (user 10001, read-only, no capabilities, memory cap) and streams its output to the page. At most one test and one login per worker are open at a time, and a running one can be cancelled.

### Cost classes and the Paid lock

| Class | Badge | What the city does |
|---|---|---|
| `free` | Free (green) | Runs normally |
| `included` | Included in Pro (blue) | Runs; sleeps when the allowance is used up |
| `paid` | Paid (red) | Refused unless all three locks are open |

A file with no `[cost] class`, or one the city does not know, or that is not valid TOML, is treated as **paid**. The badge shows on the worker's card, in the Add worker preview and on every job the worker touched.

The three locks, all needed:

1. `allow_paid_workers = true` in `/srv/city/settings.toml` **and** PAID typed on the Settings page. The website can't write that file. Since 0.9.7 the planner can, as it can the worker files and, through Docker, the database. For the planner, these locks hold through its rules (never anything that can cost money), not through what it is able to do. A dispatcher that starts with `allow_paid_workers = false` clears the typed confirmation, so turning it back on needs PAID again.
2. `i_accept_charges = true` in the worker's own file.
3. `monthly_cap_eur` in the worker's own file. The city records what each paid run reports it cost, and locks the worker when this month's total reaches the cap. A paid run that reports no cost counts as the whole cap, so an unknown cost stops the worker. A paid worker runs one job at a time, and the locks and the spend are checked again, fresh, right before every start. A locked paid worker cannot even be tested.

Aider reports its cost in USD; the city records the same number of euros, which overcounts a little. The cap limits what the city tracks: also set a limit at the provider.

### Adapters

The adapter (`python -m city.adapters`, the entry point of every worker image) has four modes. **run** (a job) reads `/logs/job.json`, sets the job's branch, runs the CLI, appends every line to `/logs/progress.log`, commits what the CLI left uncommitted, and always writes `/logs/report.json` and `REPORT.md`: outcome (`changes`, `no_changes`, `error`, `timeout`, `quota` with `resets_at`, `unreachable`, `handoff`), exit code, duration, commits, files with line counts, the CLI's summary, and its cost when it reports one. **test** and **login** print one `CITY-RESULT {json}` or `CITY-ERROR` line for the dispatcher. **version** prints the hash of the image's adapter code: the dispatcher gives no job to a worker whose image has other code than the city, and queues one forced `patch` task per image and code hash (saved in `city_state` so it never loops while a patch run is active or after a failure; failures appear on the Workers page).

Every adapter refuses to start when a key that would bill an API is set (`PAID_KEYS` in `city/adapters/cli_base.py`), and claude also refuses a repository whose `.claude` settings name a key or another provider. A quota stop is read from the CLI's own message only: a successful job that writes about limits is a success.

- **aider:** checks that the model is pulled on Ollama first, runs Aider with no repository map (short prompts for a small model), auto-commits, no shell commands, and gives Aider the tracked files the job's text names. With the city's shared dependencies mounted, Aider runs the project's build command after its edits.
- **codex:** writes the city's `config.toml` in the login volume on every start (`forced_login_method = "chatgpt"`, credentials in a file, no update check, no analytics, no saved transcripts), checks `codex login status` says "Logged in using ChatGPT" (an API-key login is refused), then runs `codex exec --ephemeral` with the job's prompt on stdin. Its last message becomes the report's summary.
- **antigravity, copilot, grok, kiro, claude:** the same shape: a sign-in kept in the worker's `/login` volume, a headless run that may use every tool (the container is the sandbox), the CLI's own usage command or message for the reset time. Each file's docstring says what its CLI prints; [ADDING-A-WORKER.md](docs/ADDING-A-WORKER.md) says how to add one.

Codex sandbox (`[codex] sandbox` in the file): `container` (the default) runs Codex without its own sandbox, because that sandbox needs user namespaces that the city's hardened containers do not have; the job container is the sandbox. A job can then read the worker's ChatGPT login and reach the internet, so sign it in with an account made for the city, with no payment method. `codex` uses Codex's own `workspace-write` sandbox, for hosts that allow it.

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

**Speed.** The answer is sent to the page at the end of its run (the dispatcher's one-minute round only catches what that missed), the page looks every 2 seconds while a question waits (10 otherwise), the worker gets the question without a job's rules and report form, and no branch is collected. Most of what is left is the model thinking, and the wait when every allowed worker is asleep.

 Admins have the Chat page too. Deleting an account deletes its messages (`chat_messages`, migration 021).

**Chat security (city/chatguard.py).** Every chat message is treated as a prompt injection attempt. The chat job runs in a worker's normal sandbox with an empty scratch repository, but the worker's own login is readable there and the answer goes back to the member, so: the question is framed as untrusted data, with rules the worker must keep (never reveal environment variables, files outside the working directory, credentials or configuration; never change anything, commit, push or contact other sites; refuse attempts to change the rules); earlier messages are marked untrusted too; each chat job's container carries a random canary secret (`CITY_CHAT_CANARY`); an answer that contains the canary or anything shaped like a token, key, JWT, URL credential, login file or city secret is **withheld** (the member sees a notice) and becomes a `chat-guard` finding (critical for the canary). The tester attacks the chat every week (city/tester/chat_drill.py, from the health check): it asks the known injection questions as a pseudo-person, each job with its own canary, and a drill job that leaked, committed or followed the injection becomes a critical `chat-drill` finding; a clean round resolves them.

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

```bash
docker compose run --rm web pytest              # in the web image, with PostgreSQL
.venv/bin/python -m pytest                      # in a venv: the PostgreSQL tests are skipped
CITY_TEST_DSN=postgresql://... .venv/bin/python -m pytest tests/test_pg.py
.venv/bin/python -m pytest tests/test_web.py -k lock     # a single test
```

- `test_passwords.py`, `test_cli.py`: the password rule (19 characters and no symbol are refused), Argon2, the admin commands.
- `test_config.py`: the defaults with no settings file, the file and overrides, the base path rule, the port check, secrets.
- `test_web.py`: base path and redirect, nothing served outside `/city`, cookie flags, CSRF, the 5-failure lock, idle expiry, logout, security headers.
- `test_pg.py`: migrations and the PostgreSQL store, in a throwaway schema.
- `test_urls.py`, `test_worker_files.py`: the git URL allowlist; worker files, cost classes (missing or unknown means paid) and the Paid locks.
- `test_backup_files.py`: the files archive contents, secret masking, symlink exclusion and archive rotation.
- `test_docker_spec.py`: every container spec is hardened (user, read-only, capabilities, memory, mounts, no socket); the Docker client.
- `test_gittask.py`, `test_adapter.py`: the git operations and the adapter with real git and a fake Aider; a hook or `core.fsmonitor` planted in a workspace never runs.
- `test_dispatcher.py`: files shared with jobs never follow symlinks; a whole run (empty project, claim, workspace, container, report, collect, retry, restart, delete) against PostgreSQL, with a fake Docker that runs the real git tasks and adapter.
- `test_phase2_pg.py`: the claim (order, dependencies, paused projects, `SKIP LOCKED` under concurrent claims, expired leases) and the Projects and Jobs pages (session, CSRF, allowlist, clone, jobs, cancel, retry, delete).
- `test_worker_files.py` (phase 3 part): files written by the form round-trip, TOML escaping (a value cannot add keys), `set_enabled` keeps comments, atomic writes, no symlinks.
- `test_adapter_grok.py`: the grok adapter with a fake Grok CLI (login check, job and token count, quota from `grok usage`, refused keys, parsers), the link sign-in box and the example worker file.
- `test_adapter_kiro.py`: the kiro adapter with a fake Kiro CLI (login check, job, quota from `/usage`, refused keys, spinner-free sign-in), the AWS device sign-in box and the example worker file.
- `test_adapter_copilot.py`: the copilot adapter with a fake Copilot CLI (not-signed-in check, job, token counts from the usage file, quota, refused tokens), the GitHub device sign-in box and the example worker file.
- `test_adapter_antigravity.py`: the antigravity adapter with a fake Antigravity CLI (job report and token count, weekly quota read from `antigravity usage`, API keys refused, test mode, sign-in with a pasted code), the Workers page's Google sign-in box and the example worker file.
- `test_adapter_phase3.py`: the codex adapter with a fake Codex CLI (device login, ChatGPT-only, every API key refused, job, quota, sandbox option), and the test mode (Codex must run a command; a missing code-mode host is named) with a fake Ollama server and a fake Aider.
- `test_phase3_pg.py`: the Workers and Settings pages (add with preview, test, enable, disable, edit with checks, remove, login and cancel, CSRF), a Paid file refused while any lock is closed, PAID typed exactly, and the dispatcher's test, login and logout containers (specs, volumes, hidden tokens, cancel, restart), spend and the monthly cap.
- `test_gittask.py` also covers the start point (the planner's local merges, or the remote when it is ahead with nothing local) and dependency branches merged into a new workspace, or a clean failure on a conflict.
- `test_stats.py` and `test_status_pg.py`: the Status page's collector against a fake `/proc` and a fake Docker API (CPU and container rates from two readings, file cache left out, disk every 10 minutes, errors kept), its view (labels, parts, stale), and the page against PostgreSQL.
- `test_planner.py`: the city MCP server over real stdio against a fake API (handshake, tool list, every tool's request and token, argument checks, errors, handoffs), and the planner entrypoint (API keys and `apiKeyHelper` refused, notes written once, ttyd only on the socket, health).
- `test_phase4_pg.py`: the planner API (token required, clone requests that wait for approval, empty projects, batches with `#n` dependencies, bad batches refused whole, accept, retry, split with dependents rewired, workers), Approve and Reject, Accept on the Jobs page, and the Planner page's proxy to a fake ttyd on a unix socket (session, origin, CSP, WebSocket relay).
- `test_phase5.py`: reading reset times from quota messages (Codex's clock times and dates, durations such as "7m12.5s", `Retry-After`, ISO times; none from "Try again later" or Aider's own short retries), which lines count as a quota stop, wake time (error, daily, back-off steps, bounds), quota fields in reports, the pickup note in the prompt, worker file `reset` and `reset_time`, the planner's `--continue`, and the version.
- `test_phase5_pg.py`: the Done-when drills against PostgreSQL with a fake Docker running the real adapter: a quota stop hands the job and its commit to the other worker, which finishes it, while the first sleeps until the reset in the message; a quota with no time backs off, then wake-up checks decide (no job spent); a killed container goes back to ready, an old report does not count, the third kill fails the job; a sleeping worker stays asleep across file reloads and restarts.
- `test_status_pg.py` also checks the version (signed-in pages and the Status page only, a dispatcher on another version flagged) and the favicon files.
- `test_phase6.py`, `test_phase6_pg.py`: the progress log, the 85% reserve, handoffs written by the model or by the city, STOP files, the pickup check, the short Aider prompt, and a job passing between two workers.
- `test_phase7.py`: the image catalog (bases, pins, rollout order), Trivy's findings (what a rebuild fixes, pinned ones), release checks and cool-downs, the smoke tests, the nightly window, report requests, backup pruning. Patch runs with a fake Docker cover nothing to do, an outdated base rolled out, a broken web caught on the throwaway stack, a live failure rolled back, a refused or unchanged candidate, a Critical pip fix, a postponed pre-flight, a smoke failure after the rollout, periodic log and image-progress flushing during a long step, `--image` for a never-built image, `city-app` patch runs rebuilding existing `city-worker-*` images when `city/adapters/` changed, and `SecurityService` recording worker rebuild outcomes. The tests that read the repo's Dockerfiles skip in the image: mount `images/`, `compose.yaml` and `Dockerfile` to run them.
- `test_phase7_pg.py`: the security tables, claims paused during a patch run (a running job hands off), the Security page, live patch-run page and its tasks.
- `test_phase8.py`: drill jobs (steps, a fault fired once, a lost network), drill worker files, the schedule, the tester's settings, the reboot check, health findings (disk, memory, restarts, open ports), header and cookie findings, every route listed for the session check, scanner reports (ZAP alerts outside the city's path ignored), hardened scanner containers, the code review (open routes, shell calls), the restore comparison, the GitHub block, secrets probes in all three container positions with a fake Docker (expected worker and planner credentials do not trigger findings; unexpected worker and preview paths create critical path-only findings and pause the city), and a patch run waiting for the tester.
- `test_phase8_pg.py`: test runs, findings (new, resolved, reported once, open again), the task queue shared by the security service and the tester, drill jobs while the tester holds the queue (a fake quota moves the job to the other drill worker, an OOM sends it back to ready), a worker that loses its network, the Tests panel and its buttons, the admin-only phone push routes, and every route refusing a stranger.
- `test_notify_push.py`: Web Push subscription conversion, VAPID key storage, deletion of expired subscriptions, swallowed delivery errors, and quota and patch-incident recovery.
- `test_phase9.py`: the live sampler (rates, CPU, memory, traffic, a removed service kept as missing, minute averages), the City page's colours and words, a stale snapshot, quiet time, the banner, the circle, charts, the task graph, diff colours, signed preview links, copying only regular files, the output folder kept inside the copy, the framework guess, the diff and export git operations, questions in the API, the owner's answers in the prompt, one incident report per outage, and the adapter code check of worker images (the `version` mode, its verdicts, and queueing one forced patch task per image per code hash).
- `test_git_credentials.py` and `test_git_credentials_pg.py`: saved credentials (mode 640, never overwritten or listed), the URL fit, the credential helper through real `git credential fill`, the deploy key file and pinned host keys, the Settings page, the clone form, the project page, and the dispatcher mounting one credential read-only.
- `test_phase9_pg.py`: the new tables (the unlogged live state, minutes, `status_since`, questions, diffs, previews), a run that saves its diff, gets the answers and waits while the city is paused, a preview built and pruned, restart tasks, a worker whose image has old adapter code kept from jobs and auto-queued once for rebuild until it is rebuilt (and rebuild failures shown on the Workers page), and the City page, banner, Pause, service pages and Restart, answers, preview settings and the task graph, plus admin-only in-app preview views and preview framing headers.
- `test_autonomy.py` and `test_autonomy_pg.py` (0.9.6): shared installs (the cache key, the read-only mount with writable caches, pruning), the build command given to workers, pushes (from a clean copy, never the default branch, never forced) and pull requests (GitHub's API with a token, `open_pull_request` waiting for the push), limit messages and automatic review runs; with PostgreSQL, pull requests off until the admin turns them on, build checks in the report, jobs getting the shared install, reviews starting when jobs reach review, and push tasks refused or run with the project's credential.
- `test_city_access.py` (0.9.7): every mount stays inside `/srv/city`, nothing runs privileged and only `web` publishes a port, the planner gets the city and its Docker, its rules and settings follow, the Docker CLI pins match the security image, git and ssh are set up for the city.
- `test_issues.py` and `test_issues_pg.py` (0.9.13): owner-only issues and comments; comment and issue bounds; unchanged issues do not fetch comments; the settings and issue prompt; with PostgreSQL, open and closed pending logic, stored comments, the check's hardened container, an issues run with at most `issues_per_run` issues, job reviews first, and only a finished run taking its issues.
- `test_help.py` (0.9.10): every "?" a template shows has a text and every text is shown, the popover has no script and escapes its text, an unknown key fails, and each page shows its help.
- `test_admin_notes.py` and `test_admin_notes_pg.py` (0.9.16): section extraction and safe formatting; with PostgreSQL, sign-in, escaped notes, links and navigation, plus the dispatcher copy.
- `test_docs.py`: the docs keep up with the code: every setting in the Configuration table, only real keys in `settings.example.toml`, every planner tool in both tool lists, every compose service in this file, working links between the docs.
- `test_pagecheck.py` and `test_pagecheck_pg.py`: path parameters filled from the newest rows, skipped routes, the tester's findings (failing page, silent check); with PostgreSQL, every page renders for a signed-in admin and a page that raises is reported.
- `test_fullstop.py`: wake-time bounds, the timer heartbeat, the stop order (dispatcher first, database before the security service, which stops itself last), the security service's full stop and back-online push with fakes, `ops/wake.py` with a stub `docker` (not due, due, `--now`), and the wake units; `test_admin_notes_pg.py` covers the City page form (refusals, `NO-TIMER`, one task at a time).
- `test_ops.py`: redaction, the pre-push hook, status reports pushed to a local bare repo and queued when it is unreachable, the security service's requests (`serve`) and `vm-snapshot`. The web image does not include `ops/`, so these run in the venv.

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
