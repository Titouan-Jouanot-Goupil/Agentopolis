# FEATURE-PHONE-NOTIFICATIONS

GitHub issue: #60. Version: 0.9.38 (unchanged).

## Goal
- Send free Web Push notifications from the installed web app for security alerts and worker quota hits.
- Keep VAPID keys in database state, subscriptions in their own table, and delivery best-effort.
- Support Android and iPhone; on iPhone, the app must be added to the Home Screen and run iOS 16.4 or later.

## Current state
- Implemented in commits `f30577e`, `3c420d8`, `dd439a0`, `d112f12` and `5ec7a1e`; final route assertions, status row and feature log are in `031ec7d`.
- The city build installs `pywebpush`; no version bump or live deployment has been made.
- Admin decision, 2026-12-13: notifications are wanted for "security alert, quota hit" only.
- `tests/test_notify_push.py` and `tests/test_docs.py`: 8 passed. Full suite: 494 passed, 103 skipped, 1 failed because the runner lacks `ssh-keygen`.
- The PostgreSQL route test is skipped when no database is available. A live phone push has not been exercised.
- Next: exercise delivery on a deployed city with a phone; that live check is unavailable in this repository session.

## Test setup
- Full suite: `python -m pytest -q`.
- PostgreSQL route tests run when a database is reachable; without one they are skipped.

## Key facts
- The `webpush_vapid` value is stored in the `city_state` table; subscription endpoints and keys are stored in `push_subscriptions`.
- Push delivery uses the browser's push service and does not require an app store.

## What works
- Admin-only Security page controls enable, disable and send a test push.
- Quota and security alert paths call the best-effort sender; expired endpoints are removed.

## What didn't work
- The full suite's `tests/test_phase8.py::test_github_block_queues_reports_until_it_is_lifted` cannot generate its test SSH key because `ssh-keygen` is not installed in this runner.
- The runner injects `safe.bareRepository=explicit`, which blocks a temporary bare repository used by another test; removing the injected Git config for the suite resolves that unrelated test failure.

## Untested ideas
- A live push to a phone has not been exercised in this repository session.
