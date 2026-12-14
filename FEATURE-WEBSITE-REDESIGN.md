# FEATURE-WEBSITE-REDESIGN

Version: 0.9.57 (unchanged).

## Goal
Establish a responsive website design system for light and dark themes, with accessible navigation, forms, tables and shared components. Apply it to City, Jobs, job details, Projects, project details and Planner on desktop and phones. Preserve existing routes, form fields, htmx attributes, JavaScript hooks, and the City map drawing. Do not add external fonts, frameworks or CDNs.

## Current state
- Job 189 (2026-12-13) implements the requested page layouts and reusable components. Existing routes, form actions and field names remain; job live updates retain `#live` and its htmx attributes. The Planner keeps its terminal and voice-control hooks.
- Full suite: 575 passed, 2 failed, 109 skipped (686 collected). The failures are the existing bare-remote push ref test and missing `ssh-keygen`; PostgreSQL page tests skip because no test DSN is configured. All 47 Jinja templates compile.
- No browser runtime or browser automation package is installed in this checkout, so the requested 360px and 1280px rendered-page checks remain unverified.
- README-LARGE links this log and describes the responsive page layouts. `pyproject.toml` remains at 0.9.57.
- Job 189 implementation commit: `3b6bdec`.
- Implementation and documentation are present in commit `bbbfe321e9`: `city.css` has shared light/dark tokens, responsive layout and component styles; both base templates render a checkbox-controlled phone drawer, and the Planner review table has a labelled horizontal scroller.
- Admin direction (2026-12-13): support desktop and phone layouts, avoid horizontal page scrolling at 360px, keep touch targets comfortable, document WCAG AA colors, and do not bump `pyproject.toml`.
- The request covers the home page, Jobs, a job page, Workers, Security, Usage, Settings, Planner and sign-in at 360px, 768px and 1280px.

## Test setup
- Full suite: `python -m pytest -q`.
- Website rules: `python -m pytest -q tests/test_web.py tests/test_help.py`.
- Page behavior: `python -m pytest -q tests/test_phase2_pg.py tests/test_phase4_pg.py tests/test_phase9_pg.py tests/test_planner.py`.
- Visual check: inspect the home page, Jobs, a job page, Workers, Security, Usage, Settings, Planner and sign-in at 360px, 768px and 1280px in a browser.

## Key facts
- `city.css` is the only stylesheet linked from the signed-in and guest base templates.
- Existing selectors used by JavaScript include `data-install-app`, `#install-steps`, `.termkeys`, `.terminal`, voice-input IDs and `data-motion-toggle`.
- Help controls rely on `.help`, `.help-pop`, stable IDs and CSS anchor names; keep them intact.

## What works
- Reuse the current `.stack` table treatment, including the Security and Usage layouts.
- Keep the City map drawing rules unchanged; adjust only its containing layout if needed.
- The Jobs and Projects tables switch to labelled phone cards, and job logs keep their existing bounded, scrollable boxes.

## What didn't work
- Not tried.

## Untested ideas
- Browser-based viewport checks at the requested widths, when a browser becomes available.
