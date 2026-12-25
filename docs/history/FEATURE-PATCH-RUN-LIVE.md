> Finished: shipped in 0.9.47. Kept as history; what is true today is in the manual.

# FEATURE-PATCH-RUN-LIVE

GitHub issue: #64. Version: unchanged (0.9.39).

## Goal
Keep a running patch run's log and per-image progress visible while long steps run, and make the Security page link to an unfinished run regardless of how it started.

## Current state
Fix committed as `a799ea4`. The run persists log and image progress every five seconds, the run page swaps both together, and the Security fragment keeps polling and links to any unfinished run. Version remains 0.9.39. No live deployment is part of this change.
- Admin decision (2026-12-13): do not bump `pyproject.toml`.

## Test setup
- `python -m pytest -q tests/test_phase7.py tests/test_phase7_pg.py`
- Full suite: `python -m pytest -q`

## Key facts
- `PatchRun.log()` appends in memory; `flush()` writes the run's images and log through `records.patch_update`.
- The existing htmx trigger runs every 5 seconds, but selects only `pre.log`.
- CLI and nightly runs can be active without an open Security task.

## What works
- A run-scoped task flushes log and image state every five seconds, including while a long async step is awaiting.
- The run page refreshes its log and image table together; the Security fragment keeps its polling attributes and links to CLI/nightly runs without an open task.
- Focused persistence, template-render, base-path and documentation checks pass. The full suite reports 501 passed, 104 skipped, and two unrelated environment failures.

## What didn't work
- Full suite has two unrelated environment failures: `test_push_from_a_clean_copy_never_the_default_branch_never_forced` is affected by the workspace Git bare-repository setting, and `test_github_block_queues_reports_until_it_is_lifted` needs missing `ssh-keygen`.
- Installing test packages into the system user site under `/tmp` failed to load a native extension; the in-repository `.venv` works.

## Untested ideas
- The PostgreSQL web-client regression test is skipped here because no test database is available; the templates are also rendered directly by non-database tests.
- No live VM drill or deployment has been run.
