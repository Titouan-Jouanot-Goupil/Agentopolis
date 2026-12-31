> Finished: shipped in 0.9.58. Kept as history; what is true today is in the manual.

# FEATURE-PHONE-PREVIEW

Job: 191. Version: unchanged.

## Goal
In the installed phone app, open a job preview inside the signed-in city page so
the strict session cookie remains in its first-party context. Keep the preview
sandboxed and allow it to be framed only by the city itself.

## Current state
- The admin-only job preview page, standalone navigation, self-only preview framing headers, sandboxed iframe and documentation are implemented in `b8a9c18`; version unchanged.
- The focused run passed 13 tests; the PostgreSQL preview integration test was skipped because PostgreSQL is unavailable.
- Full suite: 574 passed, 109 skipped, 2 failed. The failures are the existing clean-copy Git push ref assertion and the GitHub-block test, which cannot run `ssh-keygen` in this environment.
- No live phone check has been run. Version remains unchanged; no root commands are needed.
- Admin decision, 2026-12-13: keep `SameSite=Strict`; in standalone mode open the
  preview page in the same window, and preserve the existing browser behaviour.

## Test setup
- Full suite: `python -m pytest -q` with the repository's test dependencies installed.
- The existing preview route tests use PostgreSQL and skip when it is unavailable.

## Key facts
- The login cookie is `HttpOnly`, `Secure`, and `SameSite=Strict`.
- Preview files use signed URLs and a CSP sandbox with scripts enabled and a
  separate origin.

## What works
- Existing signed preview URLs let preview files load without a session cookie.
- The embedded page requires a ready preview, keeps its sandbox and provides a signed link to open in another browser context.

## What didn't work
- The job page's `_blank` preview link opens outside the installed app's
  same-origin session context.
- The first test invocation had no pytest installed. Installing the repository's test extra resolved it.
- The full suite still has the unrelated clean-copy Git push ref assertion and missing `ssh-keygen` failures.

## Untested ideas
- No live phone check has been run.
