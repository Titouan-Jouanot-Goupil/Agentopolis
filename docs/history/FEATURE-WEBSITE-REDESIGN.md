> Finished: shipped in 0.9.59. Kept as history; what is true today is in the manual.

# FEATURE-WEBSITE-REDESIGN

Version: 0.9.58 (unchanged).

## Goal
Apply the responsive design system to the website pages in three passes. Preserve existing routes, form fields, htmx attributes, JavaScript hooks, and the City map drawing. Do not add external fonts, frameworks or CDNs or bump the version for this redesign.

## Current state
- Job 189 (2026-12-13) implements the requested page layouts and reusable components. Existing routes, form actions and field names remain; job live updates retain `#live` and its htmx attributes. The Planner keeps its terminal and voice-control hooks.
- Full suite: 575 passed, 2 failed, 109 skipped (686 collected). The failures are the existing bare-remote push ref test and missing `ssh-keygen`; PostgreSQL page tests skip because no test DSN is configured. All 47 Jinja templates compile.
- No browser runtime or browser automation package is installed in this checkout, so the requested 360px and 1280px rendered-page checks remain unverified.
- README-LARGE links this log and describes the responsive page layouts. `pyproject.toml` is not bumped by these jobs.
- Job 189 implementation commit: `3b6bdec`.
- Implementation and documentation are present in commit `bbbfe321e9`: `city.css` has shared light/dark tokens, responsive layout and component styles; both base templates render a checkbox-controlled phone drawer, and the Planner review table has a labelled horizontal scroller.
- `docs/design/STYLE.md`, README-LARGE's style/status descriptions, and the signed-in base-template regression test are present. The CSS parser reports zero syntax errors; the documented text contrast pairs exceed WCAG AA.
- Job 190 is committed as `9f3d91b`; version 0.9.58 is unchanged. Workers, capabilities, Security and patch runs, Usage, Settings, For admins, sign-in and guest pages use the shared design tokens and responsive layouts. The capability matrix has a labelled keyboard-accessible scroller and sticky worker column; existing routes, forms, htmx attributes and JavaScript hooks are preserved.
- Targeted website tests: 52 passed, 13 skipped because PostgreSQL is unavailable. All 47 Jinja templates compile. Full suite: 575 passed, 2 failed, 109 skipped. The two unrelated failures are `test_push_from_a_clean_copy_never_the_default_branch_never_forced` (bare-remote ref lookup) and `test_github_block_queues_reports_until_it_is_lifted` (`ssh-keygen` is absent).
- Browser check attempt: Playwright and Chromium were installed under ignored `.venv`, but Chromium cannot start because the host is missing `libglib-2.0.so.0`. The requested 360px and 1280px checks remain unverified.
- Admin direction (2026-12-13): support desktop and phone layouts, avoid horizontal page scrolling at 360px, keep touch targets comfortable, document WCAG AA colors, and do not bump `pyproject.toml`.
- Preserve every existing route, form field, htmx attribute and JavaScript hook during page restyling.

## Test setup
- Full suite: `python -m pytest -q`.
- Website rules: `python -m pytest -q tests/test_web.py tests/test_help.py`.
- Page behavior: `python -m pytest -q tests/test_phase2_pg.py tests/test_phase4_pg.py tests/test_phase9_pg.py tests/test_planner.py`.
- Visual check for this job: inspect the Workers list and detail, Capabilities, Security, patch run, Usage, Settings, For admins, sign-in and guest pages at 360px and 1280px in a browser.

## Key facts
- `city.css` is the only stylesheet linked from the signed-in and guest base templates.
- Existing selectors used by JavaScript include `data-install-app`, `#install-steps`, `.termkeys`, `.terminal`, voice-input IDs and `data-motion-toggle`.
- Help controls rely on `.help`, `.help-pop`, stable IDs and CSS anchor names; keep them intact.

## What works
- Reuse the current `.stack` table treatment, including the Security and Usage layouts.
- Keep the City map drawing rules unchanged; adjust only its containing layout if needed.
- The Jobs and Projects tables switch to labelled phone cards, and job logs keep their existing bounded, scrollable boxes.

## What didn't work
- Chromium could not launch for viewport checks because `libglib-2.0.so.0` is absent from the host.

## Untested ideas
- Browser-based viewport checks at 360px and 1280px in an environment with Chromium's host libraries.
