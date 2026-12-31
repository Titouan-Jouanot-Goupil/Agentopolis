> Finished: shipped in 0.9.55. Kept as history; what is true today is in the manual.

# FEATURE-DAILY-IDEAS

## Goal

Let an admin configure up to ten topics and one to five ideas per day for each project. Topic ideas rotate using a per-project index; without topics, idea prompts keep their existing focus behavior. Each idea remains a report-only `idea` job with `research` capability.

## Current state

- The project form, dispatcher, records layer and migration are implemented; the feature is not deployed.
- The version remains 0.9.53 as requested.
- Implementation commit: `b85ceb2` (`Add per-project topics to daily ideas`).
- Unit tests and documentation tests pass. The full suite reports 555 passed, 109 skipped and 2 failed; both failures are unrelated environment/baseline failures: the bare-repository ref assertion and missing `ssh-keygen`.
- PostgreSQL-dependent tests (including the migration, rotation and concurrent count tests) are skipped because this environment has no `CITY_TEST_DSN`.
- Admin decision, 2026-12-13: topics are entered one per line (at most ten, 200 characters each); the daily count is one to five, defaulting to one.
- Admin decision, 2026-12-13: rotate topics across ideas, keep the index per project, include same-topic past ideas in the no-repeat context, and retain the existing focus when no topics are set.
- No version bump or live deployment is part of this change.

## Test setup

- `python -m pytest -q`
- PostgreSQL coverage: `tests/test_ideas_pg.py` and `tests/test_pg.py`

## Key facts

- The existing idea scheduler files one job per project per UTC day and serializes creation with a project-scoped PostgreSQL advisory lock.

## What works

- The migration defaults preserve the previous project behavior. Daily creation reads the saved per-day limit and topic index under the project lock, then counts and inserts under the advisory-locked transaction.

## What didn't work

- The default Python user-site install under `/tmp` cannot load a native extension in this environment.
- The route test initially compared a URL-encoded error redirect with its decoded message; the route itself returned the expected error.
- PostgreSQL behavior cannot be exercised without the test DSN.

## Untested ideas

- None.
