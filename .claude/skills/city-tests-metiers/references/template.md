# Template for TESTS_METIERS.md (Agentopolis)

Copy this structure when creating the file. Keep the areas few and broad, and keep the ids stable: never renumber, and never reuse a deleted id.

```markdown
# Tests métiers: Agentopolis

> Personal file (git-ignored): how the city must behave, in the admin's words. Read the areas you touch
> before a change, and run their checks after it.
> `asked` = the admin said it (wins) · `inferred` = taken from the code, tests or docs.
> CLAUDE.md's seven rules always apply and are not repeated here.

## How to run the checks

- Fast, no database: `.venv/bin/python -m pytest -q <node ids>`
- With PostgreSQL, on the code as it is now: `docker compose run --rm --no-deps -T -v /srv/city/app:/src:ro -w /src -e PYTHONDONTWRITEBYTECODE=1 web python -m pytest -q -p no:cacheprovider <node ids>`
- Live, the deployed city: `docker compose ps`, `docker inspect <container>`
- Known limits: <what can't be checked here, and why>

## Planner and automatic reviews
Files: city/planner/, city/mcp/, images/planner/, compose.yaml (planner), city/dispatcher/service.py (reviews)

### PLANNER-01 · <one rule in one sentence: observable behaviour>
- Source: asked on YYYY-MM-DD ("short quote of the admin")
- Check: `tests/test_x.py::test_y` → passes
- Last run: YYYY-MM-DD ✅ | ❌ <what failed> | ⚠️ <why it can't be checked here>

### PLANNER-02 · ...

## <Next area>
Files: ...

## Replaced rules

- ~~PLANNER-00 · old rule~~ replaced by PLANNER-01 on YYYY-MM-DD ("the plan has changed: ...")
```

## Writing good rules

- **The `Files:` line** decides which rules run after a change. List the files whose edit could break this area, no more. A file shared by several areas (`city/dispatcher/service.py`, `compose.yaml`) may appear in each of them.
- **Point the check at the cheapest test:** an existing pytest node id first, then a grep of a file, a live command last. If no test covers an `asked` rule, say so in the check line. A test is the best way to keep the rule, so it is worth writing one.
- **Describe what the admin sees or what the city does,** not how the code does it.
  - Good: "an automatic review cannot reach the Docker socket".
  - Weak: "review_spec() has no docker.sock bind".
- **One behaviour per rule,** so a failure points at one thing.
- **Write the check for someone who never saw the conversation:** the command, the file, the expected result.
