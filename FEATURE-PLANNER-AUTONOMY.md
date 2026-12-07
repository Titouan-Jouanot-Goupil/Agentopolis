# FEATURE-PLANNER-AUTONOMY

GitHub issues #10 (pull requests), #9 (dependencies, build checks), #5 (planner reviews by itself). Version 0.9.6.

## Goal
- #10: the planner opens pull requests (merge requests) on a project's remote, private repos included.
- #9: no dependency download in each container; workers can build their work; the city builds each job and the
  planner retries or files a fix job when the build fails.
- #5: the planner reviews jobs in review by itself, without the admin starting it.
- Rules: no paid path (headless `claude -p` draws on the Pro subscription; quota message = sleep), no key in the
  planner, everything under /srv/city, rootless hardened containers, nothing instance-specific in the repo.

## Current state
- Code written (0.9.6): migration 011, deps.py, previews build_tree, gittask push, dispatcher (job deps, build
  check, push task, maybe_review/run_review), planner review.py (idle/review), API + MCP tools, planner CLAUDE.md,
  web (project PR switch, Planner page reviews), adapters (Build section, aider --test-cmd), Node in worker images,
  compose (dispatcher mounts /srv/city/cache), make-secrets (cache/deps).
- Existing tests pass (venv and web container with PostgreSQL). Next: new tests, docs, commit, rebuild images,
  deploy, live checks (deps install, build check, auto-review run, PR push on a real project if allowed).
- User decisions:
  - PRs: the CITY pushes, in a short-lived git container with the project's saved credential. The key never enters the
    planner. MCP tool `open_pull_request`. Per-project admin switch, off by default. Only non-default branches, never
    force.
  - Auto-review: at most one run every 30 min, 16 per day (settings), with an off switch.
  - Auto-review trigger (user's idea): the DISPATCHER checks every minute for jobs waiting for review and starts a
    headless review run in the planner container (docker exec). No polling loop in the planner.

## Design
- PR push (gittask op `push`): clone the source branch from <project>/repo into a bare repo in /tmp (`--no-local`,
  so the planner-writable repo config is never used with the credential), then push to the project's URL from the DB.
  - GitLab: push options `merge_request.create/target/title/description`, MR URL parsed from the remote's output.
  - GitHub: a token credential opens the PR via the REST API; a deploy key only pushes and returns the compare link.
  - If the project has a build command, the city builds the source branch first and refuses to push a failing build.
- Deps cache: /srv/city/cache/deps/<project>/<key>/node_modules, key = sha256(install cmd, preview image id,
  package.json, lockfiles). Installed once in a preview container (egress, no secrets mounted), then mounted
  READ-ONLY at <src>/node_modules for previews, build checks and job containers; tmpfs over .cache/.vite/.vite-temp/.astro.
- Node in worker images: multi-stage copy from node:24-trixie-slim (same as the preview image).
- Build check: a job reaching review with commits gets an automatic preview build (`build_on_review`); get_report
  shows it; the auto-review waits until it is done.
- Auto-review: the dispatcher ticks every 60 s; when new jobs reached review (builds done), the gap and daily cap
  allow, it runs `python -m city.planner review <ids>` in the planner container. That command checks the admin's
  tmux session is idle, takes a lock, runs `claude -p` (stream-json, no session persistence, cwd
  /srv/city/projects/.reviews + --add-dir /srv/city/projects so `claude --continue` never picks a review run), and
  prints `CITY-RESULT {json}`. Runs are stored in `planner_reviews` and listed on the Planner page.

## Test setup
- Tests: `.venv/bin/python -m pytest -q` (no PG); with PG: `docker compose run --rm --no-deps -T -v
  /srv/city/app:/src:ro -w /src -e PYTHONDONTWRITEBYTECODE=1 web python -m pytest -q -p no:cacheprovider`.
- Build experiment: export a branch with `git archive` into /srv/city/cache/exp/src, `npm ci` in a hardened
  city-preview container on a folder with only package.json + lockfile, then build with that node_modules :ro.

## Key facts
- `claude -p` on a claude.ai login draws on subscription limits (support article, Oct 2026). Limit text:
  "You've hit your session|weekly|Opus|Sonnet limit · resets 3:45pm". -p may exit 0 with is_error true.
- Claude Code 2.1.332 has --no-session-persistence, --add-dir, --output-format stream-json, --max-budget-usd; no
  --max-turns in --help.
- tmux session_activity stays still while Claude Code idles: usable as the "admin is busy" signal.
- Worker local-model has no internet (network models): it can only build with city-provided node_modules.
- job_memory_mb default 1200; preview_memory_mb 2048.
- Dispatcher: about 2.5% CPU, 41 MiB of 256 MiB. A one-minute check costs nothing; the review run is the cost.
- Test site (Next.js 16 static export, npm lockfile, 365 packages): `npm ci` 103 s, node_modules 793 MB.
  npm 11 skips install scripts not in allowScripts (sharp, unrs-resolver): only a warning.
- Same site, node_modules mounted read-only + tmpfs on node_modules/.cache, --network none: `npm run build` OK in
  33 s at a 2048 MB cap (cgroup memory.peak 1328 MB, page cache included) and in 45 s at a 1200 MB cap.
- `npm run lint` fails on that site's main already (7 errors, 18 warnings): not the city's doing.

## What works
- Read-only node_modules from a shared cache: a Next.js build runs offline in 33-45 s.

## What didn't work

## Untested ideas
- Harden `prepare`'s fetch the same way as push (temp repo): today it runs in the planner-writable repo with the
  credential mounted (http.proxy + http.sslVerify=false in repo config could leak a token).
