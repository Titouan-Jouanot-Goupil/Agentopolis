# FEATURE-WEBSITE-REDESIGN

Version: 0.9.58 (unchanged).

## Goal
Apply the responsive design system to the website pages in three passes. Preserve existing routes, form fields, htmx attributes, JavaScript hooks, and the City map drawing. Do not add external fonts, frameworks or CDNs or bump the version for this redesign.

## Current state
- Implementation and documentation are present in commit `bbbfe321e9`: `city.css` has shared light/dark tokens, responsive layout and component styles; both base templates render a checkbox-controlled phone drawer, and the Planner review table has a labelled horizontal scroller.
- `docs/design/STYLE.md`, README-LARGE's style/status descriptions, and the signed-in base-template regression test are present. The CSS parser reports zero syntax errors; the documented text contrast pairs exceed WCAG AA.
- Job 190 updates Workers and capabilities, Security and patch runs, Usage, Settings, For admins, sign-in and guest pages. The capability matrix scrolls accessibly with a sticky worker column; worker states and sign-in boxes use the shared design tokens; page behaviors and hooks are preserved.
- Targeted website tests: 52 passed, 13 skipped because PostgreSQL is unavailable. All 47 Jinja templates compile. Full suite: 575 passed, 2 failed, 109 skipped. The two failures are unrelated environment issues: `ssh-keygen` is absent, and the bare-remote push test cannot resolve the pushed ref.
- Browser check attempt: Playwright and its Chromium build were installed under ignored `.venv`, but Chromium cannot start because the host is missing `libglib-2.0.so.0`. No 360px or 1280px viewport check has been completed.
- Admin direction (2026-12-13): support desktop and phone layouts, avoid horizontal page scrolling at 360px, keep touch targets comfortable, document WCAG AA colors, and do not bump `pyproject.toml`.
- Preserve every existing route, form field, htmx attribute and JavaScript hook during page restyling.

## Test setup
- Full suite: `python -m pytest -q`.
- Website rules: `python -m pytest -q tests/test_web.py tests/test_help.py`.
- Visual check for this job: inspect the Workers list and detail, Capabilities, Security, patch run, Usage, Settings, For admins, sign-in and guest pages at 360px and 1280px in a browser.

## Key facts
- `city.css` is the only stylesheet linked from the signed-in and guest base templates.
- Existing selectors used by JavaScript include `data-install-app`, `#install-steps`, `.termkeys`, `.terminal`, voice-input IDs and `data-motion-toggle`.
- Help controls rely on `.help`, `.help-pop`, stable IDs and CSS anchor names; keep them intact.

## What works
- Reuse the current `.stack` table treatment, including the Security and Usage layouts.
- Keep the City map drawing rules unchanged; adjust only its containing layout if needed.

## What didn't work
- Not tried.

## Untested ideas
- Browser-based viewport checks at the requested widths, when a browser becomes available.
