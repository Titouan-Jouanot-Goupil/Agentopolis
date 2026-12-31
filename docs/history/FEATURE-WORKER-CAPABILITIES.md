> Finished: shipped in 0.9.56. Kept as history; what is true today is in the manual.

# FEATURE-WORKER-CAPABILITIES

GitHub issues: none. Version: unchanged (0.9.55; no version bump for this change).

## Goal
Maintain the admin-only `/city/workers/capabilities` page with per-worker capability controls, finished-job history and queue warnings. Show each worker-capability median and the capability-wide median, and combine accuracy and speed recommendations without changing files until the admin presses Save. Worker files also support `rank` (1-100, default 50) and `save_for` (a subset of capabilities); dispatch visits by ascending rank then slug, letting weaker available workers take ordinary jobs before stronger workers.

## Current state
- Capability history, recommendations, worker rank and `save_for` parsing/forms, ranked dispatch, docs and focused tests are implemented. Final full suite: 572 passed, 109 skipped, 2 unrelated pre-existing failures. Feature commit: `d225cf0` (version remains 0.9.55). This is not deployed or pushed.
- Admin decisions: 2026-12-13, capabilities are never changed automatically; the admin must press Save after applying recommendations.
- Admin decisions: 2026-12-13, an ordinary job goes to a weaker worker when available, and stronger workers are mostly reserved for hard jobs.

## Test setup
- Full suite: `PATH=.venv/bin:$PATH python -m pytest -q` (PostgreSQL-backed tests skip without a test DSN).
- Targeted capability tests: `PATH=.venv/bin:$PATH python -m pytest -q tests/test_worker_capabilities.py tests/test_worker_capabilities_page.py`.
- Targeted ranking tests: `PATH=.venv/bin:$PATH python -m pytest -q tests/test_worker_files.py tests/test_worker_ranking.py`.
- Documentation tests: `PATH=.venv/bin:$PATH python -m pytest -q tests/test_docs.py`.

## Key facts
- `pyproject.toml` currently says 0.9.55; do not change it for this feature.
- The jobs table uses `ready` and `retry` as queued states and `claimed` while a job runs; it has no `blocked` status.

## What works
- The existing `save_worker_file` writer atomically replaces a worker file; a capabilities-only TOML edit can preserve all other text.
- Worker `rank` and `save_for` live in the parsed worker config; the dispatcher sorts by rank and slug and passes each worker's allowed capabilities to `job_claim`, without a database change.
- The records layer groups completed job results by final worker and capability; recommendations never write files.
- Per-attempt `started` and `report`/`failed` events provide timing samples; median comparisons require three timed jobs and data from at least two workers, while the worker time-limit rule only requires three timed jobs.

## What didn't work
- The system Python has no pytest. Installing the project's test extra in the ignored `.venv` made the requested suite available.
- The first rank parsing test placed its keys after a TOML table header, so they were not top-level; moving them before `[cost]` fixed the fixture.
- The full suite still fails the pre-existing `tests/test_autonomy.py::test_push_from_a_clean_copy_never_the_default_branch_never_forced` (the bare remote branch cannot be resolved) and `tests/test_phase8.py::test_github_block_queues_reports_until_it_is_lifted` (`ssh-keygen` is unavailable). Neither touches worker code.

## Untested ideas
- None.
