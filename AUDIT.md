# Audit of the city's code

Date: 2026-12-23. Audited version: 0.9.90; repairs shipped in 0.9.91. Read this for what the code is worth, area by
area, what was wrong, what was repaired and what is left. The next audit updates this file; it does not start another.

## In short

- **The city is well protected and well explained, and was too optimistic about failure.** Its walls (containers with
  no rights, no paid path, one guard per page) held everywhere we looked. What failed was the unhappy path: a reboot
  in the middle of a deploy, a database that blinks, a job cancelled then tried again within seconds.
- **The worst habit was calling a failure a success.** A patch run with a failed image ended "ok"; audit days never
  ran and the day was ticked; phone alerts were "sent" by a service that has no internet; map designs were "live" but
  not in the package. Each was green in its tests. This is why two of the marks below are new.
- **The most tangled code was in one file.** `dispatcher/service.py` (2,227 lines) and `records.py` (1,648 lines) had
  the most commits, the most paths and the most bugs. Both are now split by subject.
- 67 findings: 15 high, 37 medium, 15 low. **All 15 high ones are repaired**; what is left is listed at the end.

## How it was done

Four separate readings of the whole code (dispatcher and database; website; security, tester and deploys; adapters,
planner, tests and docs), each finding with a file, a line and a story of what goes wrong. Then tools: complexity and
size, unused code, types, known vulnerabilities, security patterns, duplicates, coverage on a real database. Each
high repair has a test; a few small ones (texts, focus, clean-ups) were only checked by the existing suite.

**What it did not do:** no load test, no attack beyond reading (the weekly scan does that), no run of the providers'
command lines, no check of the pages by a person using a screen reader. The marks are judgements by the same model
that wrote part of the code: read the numbers first.

## Marks

Out of 10. "Before" is 0.9.90, "after" is 0.9.91.

### By area

| Area | Before | After | Why |
|---|---|---|---|
| Dispatcher and database | 6 | 7.5 | Leases, hand-offs and claims are careful; a job could run twice, and slow steps blocked every job |
| Website | 7 | 8 | Every page has its guard and its form token; members saw job titles and logs, a burst of sign-ins could fill the memory |
| Security service and deploys | 6 | 8 | Candidate, test, roll back: right idea; but half-done deploys were left as they were and could be called ok |
| Tester | 6.5 | 7.5 | Rich and useful; one weekly check would have put it in a crash loop on 2026-12-27 |
| Adapters (the workers' side) | 5.5 | 7 | The shared part is good; quota detection read the model's own words; six files repeat the same helpers |
| Planner | 7 | 7.5 | Strong never-pay checks, honest results |
| Tests | 7 | 7.5 | 900 tests, real git, a real database; some only read the source text |
| Documentation | 5.5 | 6.5 | Complete but one 166 KB file, and it had fallen behind the code in nine places |

### By aspect

| Aspect | Before | After | Measured by |
|---|---|---|---|
| Correctness | 6 | 7.5 | Findings of high severity: 15, then 0 known |
| Sanity (names, dead code, duplicates) | 7.5 | 8 | 6 dead functions or constants removed, two copies of a clean-up made one |
| Spaghetti ("noodles") | 5 | 6 | Noodle index 18.2 %, then 17 % (below); biggest file 2,227 lines, then about 1,050 |
| Robustness | 5.5 | 7.5 | Every way to lose work or half a deploy that this audit found is closed |
| Security | 8.5 | 9 | 0 known vulnerability in 51 packages, 0 high finding from the pattern scan |
| Performance | 5 | 7.5 | The map: 24 queries and 50 to 90 KB for each viewer every 2 s; now one reading for all viewers and one picture |
| Accessibility | 7.5 | 8 | Alerts are spoken once, the chat is announced; two gaps left |
| Types | 5 | 5 | 176 type errors when untyped functions are checked too; nothing checks types yet |
| Lightness on the disk | 7 | 8 | Candidate images, old rows and closed workspaces now go by themselves |

### New marks, proposed by this audit

The usual marks would have given the city 7 out of 10 and missed what hurt. These name it. The first three are
computed by `python3 ops/code_health.py`, so the next audit measures the same thing; `tests/test_code_health.py`
refuses a change that makes them worse.

| Mark | What it asks | Before | After |
|---|---|---|---|
| **Noodle index** | What share of the code sits in functions too tangled to hold in one's head (over 15 paths or 80 lines)? 0 % is none | 18.2 % | 17 % |
| **Silence** | How many broad `except` blocks swallow a failure without a word? | 12 | 10 |
| **Cost of change** | Commits in 60 days x paths / 1000, per file: where the next bug will be | dispatcher 47, records 21 | split: to measure again in a month |
| **Honesty of statuses** | When the city says "ok", "sent", "live" or "done", is it true? | 4 | 8 |
| **Tests what runs** | Do the tests run what the users run (the installed package, a real database, the real container)? | 5 | 8 |
| **Undo** | Stopped at any second (reboot, crash, disk full), does it come back to a known state by itself? | 5 | 8 |
| **Blast radius** | When one part breaks, how much stops with it? | 6 | 8 |
| **Trust in words** | Does it decide from structured facts, or from sentences a model or a tool wrote? | 5 | 7 |
| **Onboarding** | Could a new worker with a small memory change one thing without reading everything? | 5 | 6.5 |

## The numbers

| | 0.9.90 |
|---|---|
| Python in `city/` | 24,903 lines, 130 files; tests 16,594 lines |
| Paths per function | 5.5 on average; 952 functions of 1,378 rated A, 17 rated E or F |
| Test coverage | 72.8 % (web 90, workers 91, sign-in 95, dispatcher 83, projects 85, planner 77, security 68, adapters 61, tester 45, planner tools 40) |
| Never run by a test | the command lines of the tester and of the security service, the attack probe, the drills' real runs (they run every Sunday instead) |
| Comments | 4 % of the lines, and a docstring at the head of nearly every file that says why it exists |
| Commits | 474; in the last 30 days: dispatcher 56, records 54, the style sheet 42 |

Most tangled functions left: `_fill` (reads a worker file, 83 paths), `start_jobs` (56), a patch run's `_run` (53),
`_run_job` (47), `worker_view` (46), the morning summary's `build` (45).

## Findings

F = repaired in 0.9.91. T = to do. A = accepted. "Read" means seen in the code, never reproduced.

### Deploys, security service, tester (D)

| Id | Severity | What went wrong | State |
|---|---|---|---|
| D-01 | High | The weekly layout check had no hour of its own: the tester would have crashed in a loop from Sunday | F |
| D-02 | High | A run with a failed image ended "ok": the release, the summary and the next steps believed it | F |
| D-03 | High | A reboot during a self-deploy left the code on one commit and the images on another, for good | F |
| D-04 | High | A deploy that failed at the third image kept the first two: the city ran two versions at once | F: all or none |
| D-05 | Medium | An error while saving a run's log ended the saving, not the run: its page froze | F |
| D-06 | Medium | Candidate images (several GB each) stayed after a refused or stopped build: the disk filled on 12-17 | F |
| D-07 | Medium | The morning summary repeated an old failure every day | F |
| D-08 | Medium | A vulnerability scan that failed for days was never said | F |
| D-09 | Medium | "Roll back" could say it was done when nothing changed | F |
| D-10 | Medium | A failed replacement of the security service itself left the deploy marked as good | F |
| D-11 | Medium | The weekly credential-theft drill probed the first worker only | F: every worker that may run |
| D-12 | Medium | The "signed out" check of every page forgot whole groups of pages | F |
| D-13 | High | The tests ran on the source folder, the site on the installed package: that is how the map designs were missing for 26 versions | F: one copy in the image |
| D-14 | Medium | The deploy command could follow another run and report its result | F |
| D-15 | Low | Scanner images are looked at again at each scan | T |
| D-16 | Low | The image checks did not import the services' own code | F |
| D-17 | Medium | The versions of the Grok and Kiro command lines and of secondary base images are never compared with new releases | T |
| D-18 | Low | Duplicate clean-up code, two unused classes | F |

### Dispatcher and database (Q)

| Id | Severity | What went wrong | State |
|---|---|---|---|
| Q-01 | High | A job whose build check or pre-review ended after a review had started waited unseen, perhaps for ever; a review that failed counted as a look | F |
| Q-02 | High | A long install outlived the lease, or a cancel then a retry within 15 seconds: two containers in one workspace | F |
| Q-03 | High | Git ran in the dispatcher itself, which holds the Docker socket, on repositories that workers write | F: in its own container |
| Q-04 | High | A closed job's workspace was deleted without checking that its commits had been brought back; a cancelled job tried again lost its work | F |
| Q-05 | High | A remote that did not answer, or two fetches at once, failed the job | F |
| Q-06 | Medium | An old verdict could land on a job that had been done again; checks nobody waited for still ran | F |
| Q-07 | Medium | Asking GitHub, or checking a credential, held up every job for minutes | F |
| Q-08 | Medium | One failing clean-up stopped every step after it | F |
| Q-09 | Medium | A database that blinked failed the running jobs | F |
| Q-10 | Medium | Old accepted jobs were deleted although a failed job still depended on them: it could never run again | F |
| Q-11 | Medium | An audit day stopped by a usage limit was over | F: up to three tries |
| Q-12 | Medium | A sleeping worker switched off then on forgot its quota | F |
| Q-13 | Medium | A reset more than 8 days away was taken as certain after 8 | F |
| Q-14 | Medium | Nine tables only ever grew | F |
| Q-15 | Medium | The audit-day worker, off duty, made the others leave it ordinary jobs | F |
| Q-16 | Medium | A container that could not be removed threw away the result of its work | F |
| Q-17 | Medium | The trap that detects a hijacked chat was set after the job could start | F |
| Q-18 | Low | Ideas, which wait for the admin, started planner reviews for nothing | F |
| Q-19 | Low | Very long GitHub issues did not fit in the run's environment | F |

### Website (W)

| Id | Severity | What went wrong | State |
|---|---|---|---|
| W-01 | High | Members saw other people's chat questions, job titles, log lines, errors and project names on the map | F |
| W-02 | High | Each password check takes 64 MB and nothing limited them: a few sign-ins at once could stop the site | F |
| W-03 | Medium | After an action, the Security page lost half of its content until reloaded | F |
| W-04 | Medium | The page check signed in as the oldest account, perhaps a member, and then checked nothing | F |
| W-05 | Medium | A page left open kept its session alive for ever | F: 12 hours idle, 30 days at most |
| W-06 | Medium | The map's refresh: 24 queries and up to 90 KB for each viewer, even in a hidden tab | F |
| W-07 | Medium | "Log in again" appeared because a job's log spoke of logins | F |
| W-08 | Medium | A project could be deleted while one of its jobs ran, if it had more than 200 jobs | F |
| W-09 | Medium | A removed admin's phone went on receiving alerts | F (phones registered before 0.9.91: no known owner, press Disable then Enable once) |
| W-10 | Low | Anyone who knows an admin's name can lock that account for 15 minutes with five wrong passwords | A: the price of the lock |
| W-11 | Low | A job's page stopped refreshing after one failed answer | F |
| W-12 | Low | The problem banner was read aloud every 10 seconds, the chat never | F |
| W-13 | Low | On a worker's page, a button loses the keyboard focus at each refresh | T |
| W-14 | Low | Some states stayed in English on the French site | F |

### Adapters, planner, tests, documentation (A)

| Id | Severity | What went wrong | State |
|---|---|---|---|
| A-01 | High | A finished job that wrote about limits was taken for a quota stop: done again, and its worker sent to sleep | F |
| A-02 | High | So was a run that the city itself had stopped at 85 % of its time | F |
| A-03 | High | Phone alerts of the dispatcher (quota, settings, release) never left: that service has no internet | F: queued, sent by the website |
| A-04 | Medium | Claude's reset time ("resets 3pm") was never read | F |
| A-05 | Medium | A Copilot job that spoke of signing in was marked as signed out | F |
| A-06 | Medium | The Add worker form lost "audit days only" and "monthly": a Claude worker would have taken every job, every day | F |
| A-07 | Medium | A repository's own Claude settings could name a paid key; not tried for real | F: refused |
| A-08 | Medium | A suite without its database skipped a seventh of the tests and passed | F when deploying; workers still run without one |
| A-09 | Medium | README-LARGE contradicted the code in nine places | F |
| A-10 | Medium | About 15 tests check the text of a file instead of what it does | T |
| A-11 | Medium | The Claude worker may answer members' questions, while [WORKER-TERMS.md](docs/WORKER-TERMS.md) says to keep it for its owner's own work | The admin decides |
| A-12 | Low | A warning after Grok's answer made it a failure | F |
| A-13 | Low | The planner's lock file protects nothing (each run has its own `/tmp`); the dispatcher starts one run at a time anyway | A, documented |
| A-14 | Low | The Usage page's planner estimate leaves out the automatic runs | T |
| A-15 | Low | The lists of paid keys live in several files | T, with the shared base below |
| A-16 | Low | Finished work logs (`FEATURE-*.md`) still say "not deployed" | T |

(Id ranges leave out a few small items repaired on the way: unused functions, comments in the wrong place.)

## What is done well

- **Never paying** is checked in three separate places, and an unclear cost counts as paid.
- **Containers**: read-only, no rights, no network unless needed, a memory cap; the website has no Docker socket.
- **Every page** has its guard and every form its token: no exception found in the whole table of routes.
- **Hand-offs**: a job passes from one model to another with its commits, its notes and a check that both agree.
- **Docstrings say why**, with the measurement or the incident behind the choice.
- **The deploy path** tests a candidate on a throwaway copy with a real database before anything is replaced.

## What is left, in order of value

1. **Untangle the six functions above**, starting with a pure "which worker takes which job" and a patch run whose
   steps are saved, so that a restart resumes it instead of undoing it.
2. **One base for the six sign-in command lines**: about 200 lines less, one list of paid keys (A-15), and one place
   for the next repair of this kind.
3. **Cover what no test runs**: the two command lines, the attack probe; then the tests that only read text (A-10).
4. **Track every pinned version** (D-17).
5. **Split README-LARGE**: the version table to a changelog, one file each for workers, security and tester; archive
   the finished work logs (A-16).
6. Small ones: W-13, A-14, D-15.
