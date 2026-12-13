# FEATURE-WEBSITE-REDESIGN

Version: 0.9.56 (unchanged).

## Goal
Establish a responsive website design system for light and dark themes, with accessible navigation, forms, tables and shared components. Preserve existing routes, form fields, htmx attributes, JavaScript hooks, and the City map drawing. Do not add external fonts, frameworks or CDNs.

## Current state
- Implementation and documentation are present in commit `bbbfe321e9`: `city.css` has shared light/dark tokens, responsive layout and component styles; both base templates render a checkbox-controlled phone drawer, and the Planner review table has a labelled horizontal scroller.
- `docs/design/STYLE.md`, README-LARGE's style/status descriptions, and the signed-in base-template regression test are present. The CSS parser reports zero syntax errors; the documented text contrast pairs exceed WCAG AA.
- Targeted website, help and docs tests pass. The full suite reports 573 passed, 2 failed and 109 skipped. The failures are unrelated environment issues: `ssh-keygen` is absent, and the bare-remote push test cannot resolve the pushed ref.
- The requested nine-page checks at 360px, 768px and 1280px remain unverified: this checkout has no browser runtime or browser automation package. The handoff refers to a job `PROGRESS.md`, but that file is not present in this checkout.
- Admin direction (2026-12-13): support desktop and phone layouts, avoid horizontal page scrolling at 360px, keep touch targets comfortable, document WCAG AA colors, and do not bump `pyproject.toml`.
- The request covers the home page, Jobs, a job page, Workers, Security, Usage, Settings, Planner and sign-in at 360px, 768px and 1280px.

## Test setup
- Full suite: `python -m pytest -q`.
- Website rules: `python -m pytest -q tests/test_web.py tests/test_help.py`.
- Visual check: inspect the home page, Jobs, a job page, Workers, Security, Usage, Settings, Planner and sign-in at 360px, 768px and 1280px in a browser.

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
