---
name: city-readme
description: "How to keep README.md and README-LARGE.md in the Agentopolis repo (/srv/city/app) true to the code. Use it whenever a change here adds, removes or renames something a reader looks up (a setting, command, service, page, button, API route, planner tool, file, phase or version), whenever someone asks to check, refresh or fix the docs, and before committing a feature, even if they only say \"update the docs\". In this repo it replaces the general readme-writing skill."
---

# Agentopolis READMEs

The repository is public, and the docs are how the admin, the planner and strangers who start their own city understand it. A stale line costs someone a failed setup, or a wrong change by the planner. CONTRIBUTING.md (section 3) holds the map of every document; this skill is the routine for the two READMEs.

## The two files

**README.md** is the front page: someone should understand the city and start it within a minute. It holds exactly, in this order:
1. the title;
2. a description of 1 to 3 sentences, ending with the status and a link to CHANGELOG.md;
3. the Technologies table (main technologies only);
4. "How to run": Prod (start your own city), Dev, Test, with commands that exist;
5. one closing line of links: README-LARGE.md, CONTRIBUTING.md, PLAN.md, the license.

Feature lists, architecture, configuration and troubleshooting stay out. They go stale fast on a front page, and README-LARGE already holds them.

**README-LARGE.md** is the complete manual; its longest parts have a page of their own in `docs/` (PLANNER, WORKERS, SECURITY, TESTER, TESTING), and only a summary and a link in it. A test keeps it under 90 KB. Each kind of fact has one home:

| Fact | Section |
|---|---|
| What each phase or version built | CHANGELOG.md (one table row per phase or version, linking its `FEATURE-*.md` when there is one; the What's new page reads it) |
| Every module and folder of the repo | Repository layout |
| Every folder under `/srv/city`, its owner and mode | The `/srv/city` folder |
| Installation, in order | Starting your own city |
| Every key of `Settings` in `city/config.py` | Configuration (key, default, meaning with its range) |
| How a part works | Its own section (Projects and jobs, Pull requests, Dependencies and build checks, The dispatcher, The City page, The planner, Automatic reviews, Workers, Website security...) |
| Where the build differs from PLAN.md | A "Where this differs from PLAN.md" note in the section concerned |
| A failure with a recognisable symptom | Troubleshooting: the symptom, then the fix |

## Routine

1. **List what changed** for a reader: `git diff --stat` (or the feature's commits), then the names a reader would search for: settings keys, commands, services, images, files, routes, pages, buttons, planner tools, versions.
2. **Grep every doc for each name** and fix or delete each stale mention:
   `grep -n "<name>" README.md README-LARGE.md docs/*.md CONTRIBUTING.md CLAUDE.md images/planner/CLAUDE.md`
   Delete text that is no longer true. Don't keep it "just in case" and don't comment it out: a reader can't tell a kept sentence from a true one.
3. **Add what is missing** in the section that owns it (the table above, and "What to update when you change something" in CONTRIBUTING.md).
4. **Check every command, path and default you wrote** against the code: `compose.yaml`, the console scripts in `pyproject.toml`, `city/cli.py`, `ops/`, `city/config.py`. Never write a command you have not found.
5. **Keep the two files consistent** where they overlap: the run commands, the technologies, the status line.
6. **Run the doc tests:** `.venv/bin/python -m pytest -q tests/test_docs.py`. They check the Configuration table, the example settings, the planner tool lists, the compose services and the links between the docs.
7. **Read your diff for instance details:** no real domain (write `example.com`), IP address, email, secret, instance setting or name of the instance's projects. The pre-push hook catches secrets, not names.
8. **Tell the user** what you removed as stale and what you added.

## Style

- Short sentences, plain words, facts; what it does and why. No marketing words.
- Imperative for instructions ("Run", "Add").
- A measured number says where it was measured ("on a Next.js 16 site with 365 packages").
- English, in the voice of the existing text.

## Examples

A CHANGELOG row: `| 9.7 | The planner has full access to the city (...) | Built |`

A Configuration row: ``| `deps_keep` | 2 | Installs kept per project (1 to 20) |``

A Troubleshooting entry: "`bind source path does not exist: /srv/city/tester`: run `./ops/make-secrets.sh` (phase 8 added that folder)."
