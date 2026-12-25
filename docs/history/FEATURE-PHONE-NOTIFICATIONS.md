> Finished: shipped in 0.9.50. Kept as history; what is true today is in the manual.

# FEATURE-PHONE-NOTIFICATIONS

GitHub issue: #60. Version: 0.9.38 (unchanged).

## Goal
- Send free Web Push notifications from the installed web app for security alerts and worker quota hits.
- Keep VAPID keys in database state, subscriptions in their own table, and delivery best-effort.
- Support Android and iPhone; on iPhone, the app must be added to the Home Screen and run iOS 16.4 or later.

## Current state
- Web Push routes, Security page controls, subscription storage, the service-worker handlers, quota/settings alerts and patch-incident alerts are implemented.
- `pywebpush` is a city dependency; the build installs it. Version remains 0.9.38. No live deployment has been made.
- Admin decision, 2026-12-13: notifications are wanted for "security alert, quota hit" only.
- Corrected the `pywebpush` subscription shape and set its request timeout to 10 seconds.
- The repository's local `main` is already merged and contains migrations only through `015_worker_quota_reset.sql`; `016_issue_comments.sql` is not present in the available main branch. Keep this feature migration numbered 016 unless that migration is supplied.
- `tests/test_notify_push.py`: 3 passed. Full suite: `1 failed, 495 passed, 103 skipped in 70.23s`; the sole failure is `tests/test_phase8.py::test_github_block_queues_reports_until_it_is_lifted`, because `ssh-keygen` is unavailable.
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
- Quota hits, sensitive settings changes and failed patch runs call the best-effort sender; expired endpoints are removed.
- `_send` transforms database rows into the Web Push `endpoint`/`keys` object and limits each send to 10 seconds.

## What didn't work
- The full suite's `tests/test_phase8.py::test_github_block_queues_reports_until_it_is_lifted` cannot generate its test SSH key because `ssh-keygen` is not installed in this runner.
- The requested migration renumber to 017 cannot be applied safely in this checkout: the merged local `main` (and the current public default branch) has no `016_issue_comments.sql` to preserve as migration 016.

## Untested ideas
- A live push to a phone has not been exercised in this repository session.
