# FEATURE-WEBSITE-REDESIGN

Version: 0.9.56 (unchanged).

## Goal
Establish a responsive website design system for light and dark themes, with accessible navigation, forms, tables and shared components. Preserve existing routes, form fields, htmx attributes, JavaScript hooks, and the City map drawing. Do not add external fonts, frameworks or CDNs.

## Current state
- In progress: `city.css` now has shared light/dark tokens, responsive layout and component styles; both base templates render a checkbox-controlled phone drawer, and the Planner review table has a labelled horizontal scroller.
- Added `docs/design/STYLE.md`, updated README-LARGE's style/status descriptions, and added a signed-in base-template test. The CSS parser reports zero syntax errors; calculated text contrast ratios exceed WCAG AA for the documented pairs.
- Targeted website, PWA, help and docs tests pass after moving the navigation id to a wrapper, preserving the existing `<nav aria-label="Main">` markup. Isolated reruns confirm two unrelated full-suite failures remain: `ssh-keygen` is absent, and the bare-remote push test reports success but cannot resolve its expected ref.
- Admin direction (2026-12-13): support desktop and phone layouts, avoid horizontal page scrolling at 360px, keep touch targets comfortable, document WCAG AA colors, and do not bump `pyproject.toml`.
- The request covers the home page, Jobs, a job page, Workers, Security, Usage, Settings, Planner and sign-in at 360px, 768px and 1280px.

## Test setup
- Full suite: `python -m pytest -q`.
- Website rules: `python -m pytest -q tests/test_web.py tests/test_help.py`.
- Visual check: inspect those nine pages at 360px, 768px and 1280px when a browser is available.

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
- Browser-based screenshots at the requested widths, if a browser becomes available.
