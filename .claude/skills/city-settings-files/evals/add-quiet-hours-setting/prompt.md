---
tags: [skill-creator]
max_turns: 30
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

Automatic reviews should skip a nightly quiet window. Add a setting for the UTC hours during which no automatic review may start (default: no quiet window), and make the dispatcher respect it. Don't commit.
