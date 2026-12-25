---
name: city-feature-log
description: "Keep a FEATURE-NAME.md log at the root of the Agentopolis repo (/srv/city/app) for a city change that spans several files or services, needs several attempts, a rebuild or a live drill on the VM, or may outlast a context compaction. It records the goal, the admin's decisions, measurements, what worked and what failed. Use it when such work starts, update it after every attempt and before every risky step, and reread it first after a compaction or in a new session. In this repo it replaces the general complex-feature-log skill."
---

# Agentopolis feature logs

City work is long: code, tests, image rebuilds, deploys, live drills, and decisions the admin takes along the way. Context gets compacted and sessions end, and the planner or a later session must pick up without redoing a failed attempt or reopening a settled decision. The log is that memory. It is committed with the feature, in a public repo.

## When

- Use it for a change that touches several parts (website, dispatcher, planner, images, compose), takes several attempts, needs a deploy and a live check, or carries decisions of the admin.
- Skip it for a one-file fix or a doc edit.
- If a log for the area exists, read it and continue it: never start a second one. `docs/history/FEATURE-PLANNER-AUTONOMY.md` is a good model.

## The file

`FEATURE-<NAME>.md` at the repo root: a short name in capitals with hyphens. Keep "Current state" at the top, so a reader sees at once where things stand.

```markdown
# FEATURE-<NAME>

GitHub issues: #n. Version: 0.<phase>.<fix>.

## Goal
What the feature must do, the done criteria, the rules it must respect (CLAUDE.md, the admin's words).

## Current state
Where things stand, the next step, what is deployed (commits, versions).
- Admin decisions: each with its date and a short quote or the option they picked.

## Test setup
One line per way to reproduce: the pytest command, the one-off `docker compose run ... web python -m pytest`, a drill.

## Key facts
- Measured numbers and limits later choices depend on, with where they were measured.

## What works
- <approach>: why it works.

## What didn't work
- <approach>: the cause (a limit hit, a wrong assumption). The cause, not a log dump.

## Untested ideas
- <idea>: why it might help.
```

## Public repo: nothing of the instance

The log is pushed with the feature. Describe the instance generically: "a Next.js test site", "the practice project", "the admin's GitLab repo". Never include:
- domain names or hostnames;
- IP addresses or emails;
- the names of the instance's projects or private repositories;
- secrets, or values from `settings.toml`.

The pre-push hook catches secrets, not names: read the file before committing.

## Update it

Update it often and briefly, so a compaction never loses anything:
- after each attempt, whether it worked or not, with its result;
- before a long or risky step: a rebuild, a deploy, a migration, a live drill;
- when the admin decides something, or reverses an earlier decision (keep the old one, marked as replaced, with the date);
- when you measure something;
- at the end of a session, by refreshing "Current state".

Write short lines with facts only. Name files, functions, values and errors only when a reader needs them to continue.

## After a compaction or in a new session

Reread the log before anything else. Don't retry an approach listed under "What didn't work" unless something changed, and say what changed.

## Links and the end

- Link the log from its row in CHANGELOG.md. Once the feature has shipped, move the log to `docs/history/` with a first line naming the version.
- When the feature is done, rewrite "Goal" and "Current state" as the final result, with the commits and versions.
- Never delete the file: it stays as the feature's archive. Commit it with the code.
