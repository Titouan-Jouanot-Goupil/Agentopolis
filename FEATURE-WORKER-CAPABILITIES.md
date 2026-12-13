# FEATURE-WORKER-CAPABILITIES

GitHub issues: none. Version: unchanged (0.9.39; the requested version bump is omitted).

## Goal
Add an admin-only `/city/workers/capabilities` page with per-worker capability controls, aggregated finished-job history, explicit recommendations and queued-job capability warnings. Saving updates only the selected worker TOML capabilities; applying recommendations only changes the form.

## Current state
- Records query, pure recommendation rules, admin-only page, save/apply actions and focused tests are implemented.
  Docs are updated. Commit `dc8540a` contains the feature. Version remains 0.9.39 as requested. The feature is not
  deployed or pushed.
- The full suite reports 497 passed, 103 skipped and 2 unrelated failures; PostgreSQL history integration is among
  the skipped tests because no test DSN is configured.
- Admin decisions: 2026-12-13, capabilities are never changed automatically; the admin must press Save after applying recommendations.

## Test setup
- Full suite: `PYTHONPATH=.venv/lib/python3.13/site-packages python -m pytest -q -o addopts=''` (PostgreSQL-backed tests skip without a test DSN).
- Targeted capability-page test: `PYTHONPATH=.venv/lib/python3.13/site-packages python -m pytest -q tests/test_worker_capabilities_page.py`.

## Key facts
- `pyproject.toml` currently says 0.9.39; do not change it for this feature.
- The jobs table uses `ready` and `retry` as queued states and `claimed` while a job runs; it has no `blocked` status.

## What works
- The existing `save_worker_file` writer atomically replaces a worker file; a capabilities-only TOML edit can preserve all other text.
- The records layer groups completed job results by final worker and capability; recommendations never write files.

## What didn't work
- The full suite also fails `tests/test_phase8.py::test_github_block_queues_reports_until_it_is_lifted` because `ssh-keygen` is unavailable, and `tests/test_autonomy.py::test_push_from_a_clean_copy_never_the_default_branch_never_forced` because the pushed branch cannot be resolved from its bare test remote. Neither touches capability code.

## Untested ideas
- None.
