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
- 0.9.6 committed (be63e38), images rebuilt, deployed 2026-12-07 15:48 UTC; migration 011 applied.
- Live checks passed: build check of a real Next.js job (shared install 114 s once, build 28 s offline); a second
  job reused the install (32 s total); get_report shows `build`; the Codex worker image builds the site under the
  1200 MB job cap with node_modules read-only (writes refused).
- Auto-review drill passed: job 59 (practice project) reached review at 15:54:32, run 1 started 45 s later, done in
  20 s (8 turns): accepted, merged, notes updated, no PR (off). No session file added (still 6).
- Fixed after the drill: docker exec gives umask 0000 (files 666 in repo): idle/review now set umask 007.
- Not done on purpose: a live push/PR (outward-facing on the user's repo; needs their go and a write-enabled key).
- User decisions:
  - PRs: the CITY pushes, in a short-lived git container with the project's saved credential. The key never enters the
    planner. MCP tool `open_pull_request`. Per-project admin switch, off by default. Only non-default branches, never
    force.
  - Auto-review: at most one run every 30 min, 16 per day (settings), with an off switch.
  - Auto-review trigger (user's idea): the DISPATCHER checks every minute for jobs waiting for review and starts a
    headless review run in the planner container (docker exec). No polling loop in the planner.

## 0.9.7: the planner has full access to the city (user decision, 2026-12-07)
- The user reversed the 2026-12-06 rule ("planner never changes the city"): "full access on the city, keep the city
  isolated from the rest of the VM" (issue #4).
- Planner container: /srv/city/app, settings.toml (now 660), /srv/city/workers rw, the rootless Docker socket,
  docker CLI + compose + buildx (same pins as the security image), openssh-client, XDG_RUNTIME_DIR, git identity
  "Agentopolis planner". Managed settings: additionalDirectories /srv/city; ask on docker compose down / volume rm /
  prunes (plus git push, rm -r, git clean).
- Deploy path for the planner: `docker compose exec -T security city-security patch --now --force --image <img>`
  (clean clone of HEAD, canary test suite, rollout one by one, rollback). Never recreate itself directly.
- Push: user chose "push, asking each time". Secret city_push_key (copy of ~/.ssh/city_code, 640) copied at start
  to /tmp/city-push-key 0600; ~/.ssh/config for `github-city` + github.com, GitHub host key pinned.
- Automatic reviews: user chose "projects only". They now run in a short-lived container from city-planner:
  planner-home volume, /srv/city/projects, planner token, egress + planner networks, /tmp exec. No socket, no app,
  no push key. `idle` is still a docker exec in the planner container (none running = idle).
- Isolation test (tests/test_city_access.py): every bind source under /srv/city or the rootless socket, secrets
  under /srv/city/secrets, one port on 127.0.0.1, no privileged/cap_add/host namespaces.

- Live (2026-12-07 22:00 UTC): from inside the planner, `docker compose ps`, git status/write in /srv/city/app,
  settings.toml writable, `ssh -T github-city` authenticated, /srv/city/secrets absent, a partial test run through
  `docker compose run ... web pytest` passed. Review run 2 ran in its own container (binds: projects + token;
  volume planner-home; nets egress + planner; /tmp exec), done in 16 s, files 660, container removed.
- compose run from the planner warns "secret file ... does not exist" (secrets are read by the daemon on the VM).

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
- Preview build via build_tree + deps.ensure in production: "installing once" then "shared install (read-only)".
- Worker image Node (COPY from a named node:24-trixie-slim stage): node v24.23.0, npm 11 in both workers; the
  security service sees the stage as a base (FROM line).
- Read-only node_modules from a shared cache: a Next.js build runs offline in 33-45 s.

## What didn't work
- A test marker in /tmp written by the test's own later `git commit` (core.fsmonitor in the repo): use tmp_path.
- A fake `claude` shell script in tmp_path inside the web container: /tmp is noexec there; run it with python.

## Untested ideas
- Harden `prepare`'s fetch the same way as push (temp repo): today it runs in the planner-writable repo with the
  credential mounted (http.proxy + http.sslVerify=false in repo config could leak a token).
