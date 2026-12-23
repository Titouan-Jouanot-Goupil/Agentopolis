> Finished: shipped in 0.9.49. Kept as history; what is true today is in the manual.

# FEATURE-IDEA-CONVERSION

## Goal

Convert an idea report into a useful, editable work job instead of copying the idea-generation prompt. New jobs use the `research` capability and `work` kind. Idea prompts identify the project repository as the current working directory and name its `README.md`.

## Current state

- Implemented in commit `4a9a25e` (version 0.9.39; the version was not bumped).
- The conversion form parses report fields into title, goal, context and done criteria. If the title or reason is missing, the full report is used as the goal.
- Markdown headings and plain-text `Title:` / section headings are both accepted. Multiline values keep their line breaks.
- The converted job is ready, has kind `work`, uses capability `research`, and the idea is accepted.
- Full suite after plain-heading support: 498 passed, 2 failed, 102 skipped. The failures are the bare-repository ref assertion in `tests/test_autonomy.py` and missing `ssh-keygen` in `tests/test_phase8.py`; the PostgreSQL route test was skipped because PostgreSQL is unavailable here.
- No live deployment was part of this change.

## Test setup

- `python -m pytest -q`
- PostgreSQL route coverage: `tests/test_phase4_pg.py::test_idea_conversion_and_dismiss_require_admin_and_csrf`

## What works

- Parsing the idea report in Python keeps report interpretation out of the template and leaves the fields editable.

## What didn't work

- The old form copied the idea job's goal, which is an instruction to propose another idea.
- The full suite still fails on the two unrelated environment/baseline failures recorded above.

## Untested ideas

- None.
