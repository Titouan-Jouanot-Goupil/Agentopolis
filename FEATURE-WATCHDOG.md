# FEATURE-WATCHDOG

GitHub issues: #160. Version: 0.9.39 (unchanged).

## Goal
Restart unhealthy services once through the security task queue, act at 85% and 95% disk, and show admin-only problems on the Security and City pages.

## Current state
- The first implementation is committed in `3bb25b5` without a full-suite result. Review found that the dispatcher could claim a watchdog restart, a recovering service could lose its pending restart state, and job-level login failures were not included in Needs you.
- Fixed those edge cases and expanded coverage. Watchdog restarts are claimed only by security, stale requests are skipped, failed or exhausted restarts retain a red finding, failed worker jobs can trigger login alerts, and only the city filesystem drives disk actions. The disk drill's small tmpfs still reports findings without affecting city job claims.
- Final full suite after all code changes: 507 passed, 2 failed, 102 skipped. The only failures are the known environment issues: `test_phase8::test_github_block_queues_reports_until_it_is_lifted` (missing `ssh-keygen`) and `test_autonomy::test_push_from_a_clean_copy_never_the_default_branch_never_forced` (Git safe-directory behavior). No watchdog or other new failure remains.
- Removing `/work/.venv` and committing this follow-up. No version bump or new setting.
- Admin decision (2026-12-13): restart only after two consecutive unhealthy checks, except the planner may wait for a third check when its admin session is active; a post-restart failure becomes a red incident and stops automatic restarts.

## Test setup
- Targeted: `python -m pytest -q tests/test_watchdog.py`.
- Full suite: create `/work/.venv`, install `.[test]`, then run system `python -m pytest -q -o addopts=` with `/work/.venv/lib/python3.13/site-packages` in `PYTHONPATH`.

## Key facts
- Unhealthy service checks are in `city/tester/health.py`; service restarts use the shared security task queue.
- Disk cleanup uses existing Docker prune commands and existing job/preview cleanup settings.
- The tester's writable projects and previews mounts are required for deleting expired job folders and preview files; Docker prune also runs through the rootless socket.

## What works
- Watchdog restart tasks are filtered out of the dispatcher's claimant and handled through the security service; current health and request state are rechecked before a restart.
- The disk drill remains a finding-only check for its tmpfs; the host disk threshold controls cleanups and job-claim pause/resume.
- Needs you shares one model across the City and Security pages, with a single Web Push TODO hook for #147.

## What didn't work
- The first implementation used the shared `restart` kind without excluding watchdog tasks from the dispatcher's claimant, so watchdog restarts were not guaranteed to run in the security service.
- The first Needs you implementation looked at worker and test state but not failed jobs assigned to a worker.
- The first focused test run failed because `health.py` used `city_busy` without importing it, and the new disk test expected `high` at 85% although the health finding is `medium` at that threshold; both are fixed.
- `tests/test_phase8.py::test_disk_memory_and_restart_findings` expected High at 96%, conflicting with the 95% Critical threshold; its expectation is corrected.
- Full-suite environment failures remain limited to the missing `ssh-keygen` test dependency and the Git safe-directory issue in the clean-copy push test.

## Untested ideas
- No live Docker restart, host disk pressure drill, or deployment was run here; the automated tests use fake Docker and records.
