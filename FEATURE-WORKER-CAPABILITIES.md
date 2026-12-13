# FEATURE-WORKER-CAPABILITIES

GitHub issues: none. Version: unchanged (0.9.39; the requested version bump is omitted).

## Goal
Maintain the admin-only `/city/workers/capabilities` page with per-worker capability controls, finished-job history and queue warnings. Show each worker-capability median and the capability-wide median, and combine accuracy and speed recommendations without changing files until the admin presses Save.

## Current state
- Speed data, recommendations, page display, docs and tests are implemented. The full suite reports 507 passed,
  105 skipped and 2 pre-existing failures in unrelated git/ssh tests. Version remains 0.9.39. This work is not
  deployed or pushed.
- The full suite reports 497 passed, 103 skipped and 2 unrelated failures; PostgreSQL history integration is among
  the skipped tests because no test DSN is configured.
- Admin decisions: 2026-12-13, capabilities are never changed automatically; the admin must press Save after applying recommendations.

## Test setup
- Full suite: `PATH=.venv/bin:$PATH python -m pytest -q` (PostgreSQL-backed tests skip without a test DSN).
- Targeted capability tests: `PATH=.venv/bin:$PATH python -m pytest -q tests/test_worker_capabilities.py tests/test_worker_capabilities_page.py`.
- Documentation tests: `PATH=.venv/bin:$PATH python -m pytest -q tests/test_docs.py`.

## Key facts
- `pyproject.toml` currently says 0.9.39; do not change it for this feature.
- The jobs table uses `ready` and `retry` as queued states and `claimed` while a job runs; it has no `blocked` status.

## What works
- The existing `save_worker_file` writer atomically replaces a worker file; a capabilities-only TOML edit can preserve all other text.
- The records layer groups completed job results by final worker and capability; recommendations never write files.
- Per-attempt `started` and `report`/`failed` events provide timing samples; median comparisons require three timed jobs and data from at least two workers, while the worker time-limit rule only requires three timed jobs.

## What didn't work
- The system Python has no pytest. Installing the project's test extra in the ignored `.venv` made the requested suite available.
- The full suite failed the pre-existing `tests/test_autonomy.py::test_push_from_a_clean_copy_never_the_default_branch_never_forced` (the bare remote branch cannot be resolved) and `tests/test_phase8.py::test_github_block_queues_reports_until_it_is_lifted` (`ssh-keygen` is unavailable). Neither touches capability code.

## Untested ideas
- None.
