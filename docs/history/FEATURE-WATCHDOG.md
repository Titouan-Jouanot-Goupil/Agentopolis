> Finished: shipped in 0.9.48. Kept as history; what is true today is in the manual.

# FEATURE-WATCHDOG

GitHub issues: #160. Version: 0.9.39 (unchanged).

## Goal
Restart unhealthy services once through the security task queue, clean and pause jobs at the disk thresholds with automatic resume, and show the four admin-only problem cases on the City and Security pages with a Web Push integration hook.

## Current state
- Implemented in `3bb25b5`, with the restart-ownership correction in `a8a2963` and disk-cleanup correction in `06799d1`. Version remains `0.9.39`; no new settings.
- Security claims restart tasks only when requested by the watchdog; the dispatcher keeps ordinary admin restarts.
- At 85%, the tester prunes Docker images/build cache and requests immediate job/preview cleanup from the dispatcher; tester project and preview mounts are removed.
- At 95%, claims pause and resume below 90%. The drill tmpfs still produces findings but cannot trigger city disk actions.
- Needs you is shared by the City and Security pages and covers worker login failures, all real workers unavailable with ready jobs, three relevant planner review failures, and two failed patch/self-deploy runs. Web Push is not implemented here; `notify_needs_you` is the TODO hook for #147.
- Full suite after the corrections: 511 passed, 2 failed, 102 skipped. Failures are the existing clean-copy Git push assertion and missing `ssh-keygen`; the changed watchdog tests pass.
- No live VM deployment or disk/service drill was run in this environment; the two corrections are committed in `a8a2963` and `06799d1`.
- Admin decision (2026-12-13): restart only after two consecutive unhealthy checks, except the planner may wait for a third check when its admin session is active; a post-restart failure becomes a red incident and stops automatic restarts.

## Test setup
- Targeted: `python -m pytest -q tests/test_watchdog.py`.
- Full suite: `python -m venv /work/.venv && /work/.venv/bin/python -m pip install -q -e '.[test]'`, then `PYTHONPATH=/work/.venv/lib/python3.13/site-packages python -m pytest -q -o addopts=`. Delete `/work/.venv` after the run.

## Key facts
- Unhealthy service checks are in `city/tester/health.py`; watchdog restarts use a requester-filtered security-task claim while admin restarts remain dispatcher-owned.
- Docker image and builder pruning runs in the tester; a persistent state request makes the dispatcher clean projects and previews using the existing retention settings.

## What works
- Watchdog restart tasks are filtered out of the dispatcher's claimant and handled through the security service; current health and request state are rechecked before a restart.
- The disk drill remains a finding-only check for its tmpfs; the host disk threshold controls cleanups and job-claim pause/resume.
- Needs you shares one model across the City and Security pages, with a single Web Push TODO hook for #147.

## What didn't work
- The first implementation used the shared `restart` kind without excluding watchdog tasks from the dispatcher's claimant, so watchdog restarts were not guaranteed to run in the security service.
- The first follow-up still let the security service claim ordinary restart tasks and mounted projects/previews writable in the tester; requester filtering and dispatcher-owned cleanup now close both gaps.
- The first Needs you implementation looked at worker and test state but not failed jobs assigned to a worker.
- The first focused test run failed because `health.py` used `city_busy` without importing it, and the new disk test expected `high` at 85% although the health finding is `medium` at that threshold; both are fixed.
- `tests/test_phase8.py::test_disk_memory_and_restart_findings` expected High at 96%, conflicting with the 95% Critical threshold; its expectation is corrected.
- A full-suite run first caught a stale fake task-claim signature; it was updated and the full suite rerun.
- The two remaining full-suite failures are environment issues: `ssh-keygen` is unavailable and the clean-copy Git push test cannot resolve the pushed ref in this environment.

## Untested ideas
- No live Docker restart, host disk pressure drill, or deployment was run here; the automated tests use fake Docker and records.
