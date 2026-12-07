---
name: city-tests-metiers
description: "Keep the admin's rules for how the Agentopolis city must behave in TESTS_METIERS.md (git-ignored, at the root of /srv/city/app), and check the ones a change could break. Use it before and after any change to the city's code, compose.yaml, images or settings. Use it also the moment the admin states, corrects or reverses how the city should work (\"the planner should...\", \"never...\", \"keep...\", \"the plan has changed\", a complaint about what the city did), even in passing. In this repo it replaces the general tests-metiers skill."
---

# Agentopolis rules ("tests métiers")

The admin builds the city over many sessions, and tells the planner and Claude Code sessions how it must behave: "3032 wins everywhere", "the planner should have full access on the city", "automatic reviews: projects only", "push, asking each time". Code comments and git history don't keep those sentences, conversations get compacted, and a later change can quietly undo one. Then the admin has to say it again. This file stops that.

How it works:
1. Every rule goes into `TESTS_METIERS.md`, close to the admin's own words, with a way to check it.
2. Before changing the city, read the rules of the areas you will touch.
3. After the change, run only the checks your change could affect, and report them.

Keep it cheap: it runs on almost every change, so target precisely.

## The file

- **Where:** `TESTS_METIERS.md` at the repo root (`/srv/city/app`). It is personal working memory, not project documentation.
- **Not committed:** it is listed in `.gitignore`. The planner sees it, because it mounts `/srv/city/app`; a fresh clone doesn't have it.
- **Language:** English, because the admin writes to the city in English.
- **Format:** see `references/template.md`.
- **Its relation to CLAUDE.md:** CLAUDE.md holds the seven rules that must never break, so don't copy them here. Add a rule here when the admin restates, sharpens or changes one, or when they decide something CLAUDE.md doesn't cover.

### Areas

Each area starts with a `Files:` line, which makes the selection after a change mechanical:

| Area | Files (example) |
|---|---|
| Planner and automatic reviews | `city/planner/`, `city/mcp/`, `images/planner/`, the planner part of `compose.yaml`, the review part of `city/dispatcher/service.py` |
| Pull requests and git | `city/projects/`, the push part of `city/dispatcher/service.py`, `city/web/routes/api.py` |
| Builds and dependencies | `city/dispatcher/deps.py`, `city/dispatcher/previews.py`, `images/preview/`, `images/worker-*/` |
| Jobs and workers | `city/dispatcher/service.py`, `city/records.py`, `city/adapters/`, `city/workers/` |
| Website and security | `city/web/`, `city/auth/`, `ops/nginx/` |
| Costs | `city/workers/files.py`, `city/adapters/`, `city/planner/` |
| Hosting and isolation | `compose.yaml`, `ops/`, `Dockerfile`, `images/` |
| Docs | `README.md`, `README-LARGE.md`, `CONTRIBUTING.md`, `CLAUDE.md`, `settings.example.toml` |

### Each rule

- **An id:** `PLANNER-03`, an area prefix and a number. Never reuse or renumber one.
- **The rule:** one or two sentences of observable behaviour.
- **The source:** `asked` (the admin said it: the date and a short quote, or the option they picked in a question) or `inferred` (from the code or the docs). An `asked` rule outranks an `inferred` one, and your own taste.
- **The check:** the cheapest one that answers yes or no. In order:
  1. the pytest node id of an existing test (`tests/test_city_access.py::test_every_mount_stays_inside_the_city`);
  2. a grep of a file (`grep -c '"Bash(git push \*)"' images/planner/managed-settings.json`);
  3. a live command on the VM, only when nothing lighter works (`docker compose ps`, `docker inspect`).
- **The last run:** the date and `✅`, `❌` or `⚠️` with the reason it couldn't be checked here.

## Workflow

### 1. Before changing the city

If the file exists, don't read all of it. Run `grep -n "^## \|^Files" TESTS_METIERS.md`, then read only the areas whose files you will edit.

If it doesn't exist, create it and add `TESTS_METIERS.md` to `.gitignore`:
- Bootstrap from the admin's decisions first: this conversation, the planner's notes, `FEATURE-*.md` ("User decisions"), and the "differs from PLAN.md" notes in README-LARGE. Record those as `asked`.
- Then add the behaviour the existing tests already pin down, as `inferred`.
- A dozen good rules beat sixty vague ones.
- Tell the admin the file was created and list the `asked` rules you captured, so they can correct them.

If the request conflicts with an `asked` rule, say so and ask which one wins. Don't pick silently, and don't refuse: the admin may well have changed their mind. This admin does reverse decisions ("The plan has changed"). When they do, strike the old rule, keeping its text, the date and what replaced it, then add the new rule.

### 2. When the admin states a requirement

Record it right away, in the same turn, before the nuance is lost. Requirements hide in an explicit "I want", in a complaint ("the planner pushed without asking"), in a correction of your work, or in an option the admin picks in a question. Turn a complaint into the positive behaviour it implies. Keep the admin's words in the source line. One message can hold several rules, and "keep X" said while asking for Y is a rule too.

Don't record what only concerns the current task, or what the code and the test suite already make obvious.

### 3. After changing the city

1. **Select:** `git diff --name-only`, plus any new files. Keep the areas whose `Files:` line matches, and within them, only the rules the change could plausibly affect. A changed file that no area covers: add it to the right `Files:` line, or say that no rule covers it. Never fall back to checking everything.
2. **Check, cheapest first.** Run the selected test ids in one command:
   ```bash
   .venv/bin/python -m pytest -q <node ids>
   ```
   For tests that need PostgreSQL, run on the code as it is now:
   ```bash
   docker compose run --rm --no-deps -T -v /srv/city/app:/src:ro -w /src -e PYTHONDONTWRITEBYTECODE=1 web python -m pytest -q -p no:cacheprovider <node ids>
   ```
   Use a live check only for a rule about the deployed city.
3. **Fix a ❌ before finishing,** or tell the admin plainly that you can't.
4. **Update each rule's last run,** then report in a short table, with one line naming the areas out of scope:

| Rule | Result | Comment |
|---|---|---|
| PLANNER-02 · automatic reviews get the projects only | ✅ | test_automatic_reviews_start_when_jobs_reach_review |
| HOST-01 · nothing outside /srv/city is mounted | ✅ | test_every_mount_stays_inside_the_city |

When no area was touched (a README typo, say), skip the checks and say so in one line.
