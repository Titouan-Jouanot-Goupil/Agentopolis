# Automatic issue runs (issue #27)

## Goal

The planner checks the city's GitHub issues by itself and turns them into jobs, so the admin can ask for a change by
opening an issue.

## Decisions of the admin (2026-12-10)

- **Whose issues:** only the repository owner's. Everyone else's are ignored: the repository is public, and an
  unattended planner run must not be steered by strangers.
- **What the planner does:** a small, clear issue becomes jobs at once. A large or vague one gets a short plan and
  questions under "## For the admin", and waits.
- **Delivery:** workers write city changes in a city project cloned from the public repo. The planner reviews and
  merges there; the city opens a pull request; the admin merges it on GitHub; then the planner brings it into
  `/srv/city/app`, tests and deploys.
- **Frequency:** look for issues every hour. A planner run starts only when an issue is new or edited, within the
  automatic reviews' gap and daily cap.

## Design

1. `city/issues.py` (standard library), run by the dispatcher in a short-lived container from `city-app` on the
   `egress` network (the dispatcher has no internet): one GitHub REST request per page,
   `/repos/<owner>/<repo>/issues?state=open&creator=<owner>`, no token. Pull requests and any issue whose author is
   not the owner (`author_association` OWNER and the same login) are dropped. Prints `CITY-RESULT {"issues": [...]}`.
2. Table `github_issues` (migration 012): one row per issue, `handled_updated_at` = the issue's `updated_at` when a
   run last took it. Pending = open and never handled, or edited since.
3. `maybe_review`: job reviews first. When none is due and issues are pending, an **issues run**
   (`planner_reviews.kind = 'issues'`) with at most `issues_per_run` of them, through the same gap, daily cap, idle
   check and limit sleep. The issues go to the run in `CITY_ISSUES_JSON`. Only a `done` run marks them handled.
4. `python -m city.planner issues`: `claude -p` with the issues prompt (file jobs, or a plan under "For the admin",
   or "can be closed").

Settings: `issues_repo` (owner/name, empty = off), `issues_project`, `issues_check_minutes` (60),
`issues_per_run` (5).

## State

- 0.9.13: built and tested (suite with PostgreSQL). To deploy: `city-app` (dispatcher, migration), then
  `city-planner` (the `issues` mode; restarts the planner's session).
- Needed from the admin before it does anything: approve the clone of the public repo as a city project, set
  `issues_repo` and `issues_project` in settings.toml, and turn pull requests on for that project with a write
  credential.

## Untested ideas

- Close an issue from the city when its pull request is merged (needs a token that can write issues).
- Read images in issues (several issues are only a screenshot); today they wait for the admin.
