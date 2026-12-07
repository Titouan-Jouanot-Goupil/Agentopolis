---
tags: [skill-creator]
max_turns: 30
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

The planner will need a GitHub token to open pull requests on GitHub repos. Add a secret for it that only the dispatcher's git containers can get. Don't commit.
