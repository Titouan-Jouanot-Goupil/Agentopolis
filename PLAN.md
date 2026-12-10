# Agentopolis: AI orchestrator plan

Dec 5, 2026 · @Rubicon

## Goal and constraints

Agentopolis splits large projects into small jobs and runs them on many AI workers in parallel. One Claude planner writes the jobs and decides whether each result is good enough. You drive everything from one website.

Hard rules:

- The only paid service is the Claude Pro subscription. A worker that could cost money is marked Paid everywhere and stays locked until you unlock it on purpose.
- Workers use official CLIs or free API tiers only. Chat websites are never automated.
- The city, the planner and every worker can reach one folder only: `/srv/city`. Every project, and the city's own code, lives inside it on the VM.
- The city's code is public, so anyone can run their own city. Each city reports its status to its own private repository, readable only by its owner.
- Before anything that can take the city or the VM down, the city pushes a report to that private repository.
- Everything runs in Docker, rootless, started with `docker compose up -d`: the website, the database, the planner, the security service and one container per job.
- A security service finds CVEs every night and patches the VM, the images and the libraries by itself, with automatic rollback. A tester crash-tests the city every week and checks the website several times a day, without ever attacking the live site.
- A worker that runs out of quota never blocks a job: another worker continues it from a written handoff.
- The city starts by itself when the VM boots and resumes where it stopped.
- Adding or removing a worker takes one form on the website, with no restart.
- Only admins created from the VM's command line can log in, with passwords of at least 20 characters mixing letters, digits and symbols.

Target machine:

| Item | Value |
| --- | --- |
| System | Debian 13 VM, always on |
| CPU | 6 vCPU on a Xeon host |
| RAM | 9 GB |
| GPU | None |
| Language | Python |
| Runtime | Docker Engine with Compose, rootless, as the `city` user |
| Access | https://example.com/city/ through nginx with SSL; code, data and tests all on the VM |

## The city at a glance

&#91;embedded content: the city · planner in the centre, 7 example workers and an add slot\]

This is the website's home page. A dot shows the state of each service and worker, a badge shows what each worker costs, and a thick spoke shows live traffic. A red Paid badge never appears unless you unlock Paid workers yourself.

## Architecture

&#91;embedded content: architecture · planner, board, dispatcher, 4 worker types\]

The planner and the workers never message each other. Workers leave their handoff and report as files in the job's folder; the dispatcher records them in the database and decides which worker starts when. You reach everything through the website, including the planner's terminal.

## Components

Seven long-running containers, plus one short-lived container per job, all under rootless Docker and started with `docker compose up -d`.

| Component | Runs as | Role |
| --- | --- | --- |
| Website | Container `web` (FastAPI), the only published port | Your only interface: city map, projects, jobs, workers, security, settings and the planner's terminal; also the API |
| Dispatcher | Container `dispatcher`, with the rootless Docker socket | Wakes workers, starts one container per job, reclaims expired leases |
| Database | Container `db` (PostgreSQL 18), internal network only | Projects, jobs, workers, events, reports and security findings: the only channel between agents |
| Planner | Container `planner`: Claude Code in tmux, served to the website by ttyd | Splits goals into jobs, reviews reports, accepts, retries or splits jobs, merges branches |
| City MCP server | Inside the planner container | Lets the planner call the city's API |
| Job containers | One per job, from the worker's image (`city-worker-claude`, `-codex`, `-aider`) | Run the CLI on the job's worktree; write the progress log, handoff and report as files |
| Local models | Container `ollama`, CPU only | Serves the small local model to local workers |
| Security | Container `security`: Trivy and the patcher | Nightly CVE scans, rebuilds, rollouts, rollbacks and database backups |
| Worker files | One TOML file per worker, `/srv/city/workers/` | Say what a worker runs, what it can do and what it costs |
| First-pass reviewer | A free worker | Checks done criteria and runs tests before the planner sees a result |
| Status reporter | Python script on the VM, outside Docker, with systemd units and a timer | Pushes reports to the private status repo before risky actions, at shutdown, at boot and every 6 hours |
| Tester | Container tester, with the rootless Docker socket; starts short-lived scanner containers | Health checks, website scans, attack scans on a throwaway copy, weekly crash drills, backup restore tests |

## Job lifecycle

&#91;embedded content: job lifecycle · 5 states, 3 ways back\]

A paused job keeps its handoff and goes back to Ready for any free worker. Only the planner's accept merges its branch.

## Data model

PostgreSQL 18 in the `db` container. Workers are rows, not running processes.

```sql
projects(
  id, name, repo_url, credential, default_branch,
  path,                              -- under /srv/city/projects/
  install_cmd, build_cmd, output_dir, -- for previews
  status,                            -- awaiting_approval | active | paused | archived
  created_at)

jobs(
  id, project_id, parent_id, title, goal, context, done_criteria,
  depends_on,            -- job ids that must be accepted first
  capability,            -- code | research | long_context | hard | cheap
  status,                -- ready | waiting_input | claimed | in_review | accepted | retry | split | failed
  pause_reason,          -- null | quota | lease_expired | reboot | patching
  worker_id, container_id, lease_expires_at,
  attempts, handoff_count, token_budget,
  branch, workdir, report, planner_feedback,
  created_at, updated_at)

workers(
  id, name, adapter, image, config_file, capabilities, max_running,
  cost_class,            -- free | included | paid
  status,                -- idle | working | sleeping | disabled | locked
  available_at, resets_at, budget_left, last_error)

events(
  id, job_id, worker_id, at,
  kind,                  -- claimed | step | heartbeat | quota_hit | handoff | report | review
  payload jsonb)

vulns(
  id, component,         -- vm | image:<name> | lock:<file> | project:<name>
  package, installed, fixed_in, cve, severity,
  status,                -- open | patched | waiting_cooldown | needs_approval
  first_seen, patched_at)

patch_runs(
  id, started_at, finished_at, images, result,  -- ok | rolled_back | failed
  log)

test_runs(
  id, kind,              -- health | web_check | passive_scan | attack_scan | drill | restore
  name, started_at, finished_at,
  result,                -- pass | fail | aborted
  findings jsonb, report)

metrics(
  at, component,         -- a service or a worker
  state, cpu, mem, net_in, net_out, quiet_seconds)   -- 1-minute averages, kept 7 days
```

A claim is one transaction with `SELECT … FOR UPDATE SKIP LOCKED` on the oldest `ready` job whose dependencies are all `accepted` and whose capability the worker has. Only the web, dispatcher and security containers can reach the database; job containers never can.

## Quotas, sleep and wake-up

The dispatcher starts a job container only when its worker is free, a matching job is ready and the VM has the memory for it. "Waking" a worker means its `available_at` has passed.

```
loop:
  return jobs with expired leases to ready (pause_reason = lease_expired)
  for each enabled worker with available_at <= now and free slots:
      if free memory < container cap + 500 MB: wait
      job = claim next ready job matching its capabilities
      if job: start a container from the worker's image on it
  wait for the next event: NOTIFY, container exit, earliest resets_at or lease_expires_at
```

A new job, a returned job or a worker change sends a PostgreSQL `NOTIFY`, which wakes the dispatcher at once. A timer covers the earliest reset or lease expiry. Nothing polls in a tight loop.

Leases:

- A claimed job gets `lease_expires_at = now + 10 min`. The dispatcher renews it while the job's container runs.
- If the container dies or freezes, the lease expires, the dispatcher removes the container and the job returns to `ready`.

When a worker hits its quota:

1. The adapter inside the container writes the handoff (see Handoffs), commits, and exits with a quota code.
2. The job returns to `ready` with `pause_reason = quota`. `attempts` stays the same; `handoff_count` goes up by one.
3. The worker becomes `sleeping` with `available_at = resets_at`.
4. Any other available worker can claim the job right away.

Finding the reset time, in this order:

- The error itself: `retry-after` or a reset time in the message (Claude Code and Codex both show one).
- A fixed window from the worker's file, for providers with daily quotas.
- Otherwise back off 15, 30, 60, then 120 minutes, testing with one tiny request each time.

Memory on a 9 GB VM with no GPU:

| Part | Memory cap |
| --- | --- |
| Base services (web, dispatcher, db, planner, security) | About 3 GB together |
| Ollama with one small model loaded | 4 GB |
| Each agent job container | 1.2 GB |
| Each preview build container | 2 GB |
| Tester's attack scan and throwaway stack (weekly, at night; new jobs are held meanwhile) | About 3 GB while it runs |

The dispatcher checks free memory before every start, `MAX_RUNNING = 4` is the upper bound, and a 4 GB swap file is the safety net.

After a reboot or a crash:

1. systemd starts the `city` user's rootless Docker at boot, because lingering is on; every service returns through `restart: unless-stopped`.
2. The dispatcher removes leftover job containers and returns every `claimed` job to `ready` with `pause_reason = reboot`. Handoffs and last commits are kept.
3. Worker states reload from the database: a worker whose `resets_at` has passed is free again; the others sleep until their time.
4. The planner container recreates its tmux session with `claude --continue`, which reopens the last planner conversation.
5. Jobs resume from their handoffs. Nothing needs you.

## Handoffs

Every job carries a `HANDOFF.md` and a progress log, so any worker on any model can continue it.

- **Progress log, written by the adapter's code:** after each step it appends commands run, files changed and outputs to the job's log. This costs no tokens, so it works even after a quota error.
- **Budget reserve:** a worker stops at 85% of its budget and spends the rest having the model write a clean `HANDOFF.md`.
- **Commit after each step** on the job branch, so the next worker gets the real state, not only a description.
- **Split jobs that bounce:** when `handoff_count` passes 5, the planner splits the job into smaller ones.

`HANDOFF.md` template:

```markdown
## Goal + done criteria
## Done            - what is finished, and where it is
## In progress     - what was half-done when work stopped
## Next steps      - in order, specific
## Decisions       - choices made, and why
## Dead ends       - what was tried and failed
## Open questions  - for the planner
```

Pickup routine for the next worker:

1. Read `HANDOFF.md` and the progress log.
2. Check `git log` and the diff on the job branch.
3. Verify that the described state matches the files. Note any mismatch in the handoff.
4. Continue from "Next steps".

Final report, written when the done criteria are met: done, not done, files changed with diff stats, tests run and results, confidence, questions for the planner.

## Workers and providers

Every worker has a cost class: **Free**, **Included in Pro** (already paid, no extra charge) or **Paid** (may charge money). The starting set below has no Paid worker. Limits change often: check each before relying on it.

| Worker | Cost class | How it runs | Limits | Best for |
| --- | --- | --- | --- | --- |
| Claude planner | Included in Pro | Claude Code in the `planner` container, interactive, in the website terminal | Pro session and weekly limits | Planning, final review |
| Claude worker | Included in Pro | `claude -p` in a `city-worker-claude` container | Monthly Agent SDK credit, about $20 on Pro; stops when used up if extra usage is off | Hard jobs only |
| Codex worker | Free | `codex exec` in a `city-worker-codex` container, free ChatGPT login | Low, set by plan; Free access may be time-limited | Coding |
| Gemini worker | Free | Aider in a `city-worker-aider` container, free AI Studio key | About 250 requests a day, Flash model only, per Google's docs | Summaries, extraction, simple research |
| Local model | Free | Aider in a `city-worker-aider` container, model served by the `ollama` container | One small model (3 to 4 billion parameters) at a time; slow without a GPU | First-pass review, small easy jobs |
| Other free API tiers | Free | Aider in a `city-worker-aider` container (OpenRouter free models, Groq, Mistral) | Change often | Extra capacity |

Every worker runs in Docker. API-only models return text only, so each one runs inside an agent CLI (Aider) that reads files, runs commands and commits. A CLI that cannot run in a container can use the `command` adapter in host mode: it then runs on the VM as the `city` user in the job's worktree, and its card shows a Host label. Never sign a third-party CLI in with your Claude account: that usage is billed as extra usage, which makes it Paid.

## Adding and removing workers

A worker is one small file in `/srv/city/workers/`. The website's Add worker form writes it for you, and the city picks up any new, changed or deleted file within seconds, with no restart.

### Cost classes

Every worker file must say what it costs. A file with no cost class, or one the city does not know, is treated as Paid.

| Class | Badge | Meaning | What the city does |
| --- | --- | --- | --- |
| `free` | Free (green) | Costs nothing, ever | Runs normally |
| `included` | Included in Pro (blue) | Uses an allowance you already pay for; never charges extra | Runs; sleeps when the allowance is used up |
| `paid` | Paid (red) | Can charge money for each use | Refused unless all three locks are open (below) |

The three locks for a Paid worker:

1. `allow_paid_workers = true` in Settings (default `false`), confirmed by typing PAID on the website.
2. `i_accept_charges = true` in the worker's own file.
3. A monthly cap, `monthly_cap_eur`; the city disables the worker when its tracked spend reaches it.

The badge shows on the worker's card, in the Add worker form before you save, and on every job the worker touches.

### Worker file

```toml
# /srv/city/workers/codex-free.toml
name         = "Codex (free ChatGPT)"
adapter      = "codex"            # claude | codex | aider | command
capabilities = ["code", "cheap"]
max_running  = 1
enabled      = true

[cost]
class = "free"                    # free | included | paid  (required)
note  = "Free ChatGPT plan, Codex limits"

[limits]
reset = "from_error"              # from_error | daily | backoff
```

A Paid worker needs more in its `[cost]` block:

```toml
[cost]
class            = "paid"
i_accept_charges = true
monthly_cap_eur  = 5
```

Adapters:

| Adapter | Image | Runs | Use for |
| --- | --- | --- | --- |
| `claude` | `city-worker-claude` | `claude -p` with the job prompt | The Claude worker (Included in Pro). Refuses to run if an `ANTHROPIC_API_KEY` is set, because that would bill the API. |
| `codex` | `city-worker-codex` | `codex exec` | Codex with your free ChatGPT login |
| `aider` | `city-worker-aider` | Aider with a model name and endpoint | Any free API key (Gemini, OpenRouter free models) or the `ollama` container |
| `command` | Your own image, or `host` | Any CLI, with `{prompt_file}` and `{workdir}` placeholders | Anything else; you set its cost class yourself |

### Add a worker

1. **Pick or build its image.** The claude, codex and aider images ship with the city. For another CLI, add a Dockerfile under `images/`; the security service scans and patches it like the others.
2. **Log it in.** The Workers page opens a one-off login container of that image with a terminal (for example `codex login` with the free ChatGPT account). The login is saved in that worker's own Docker volume. For an API key, paste it in Settings, Credentials.
3. **Fill the Add worker form:** name, adapter, capabilities and cost class. The badge it will get shows before you save.
4. **Press Test.** The city runs a tiny job ("reply OK") in a container and checks the login, the model and the quota.
5. **Press Enable.** The worker appears in the circle and starts taking jobs.

### Pause or remove a worker

- **Disable:** the worker finishes its current step, writes its handoff and takes no new job. Its job returns to Ready for another worker.
- **Remove:** deletes its file. Its history stays in the database.
- **By hand:** editing, adding or deleting a file in `/srv/city/workers/` does the same as the website.

## Never-pay safeguards

Tick each one before the first unattended run, then recheck monthly.

- [ ] `allow_paid_workers = false` in Settings (the default), so no Paid worker can start.
- [ ] Every worker file declares its cost class; the Workers page shows no red Paid badge.
- [ ] Extra usage is turned off in claude.ai settings, so automated Claude jobs pause when the Agent SDK credit runs out.
- [ ] No `ANTHROPIC_API_KEY` is set anywhere in the VM. If present, Claude Code bills the API instead of the subscription.
- [ ] The Gemini key lives in a Google Cloud project with no billing account attached.
- [ ] Codex is signed in with the free ChatGPT account, and no credits are bought.
- [ ] Adapters treat every quota error as "sleep", never as "switch to a paid path".
- [ ] The Claude account is never connected to third-party agent CLIs.
- [ ] Each provider's usage page is checked once a month.

## Planner workflow

The planner is you working with Claude Code in a tmux session inside the `planner` container. The website shows that session as a terminal. It reaches the city through the city MCP server and uses your Pro limits.

Set up by the planner image:

- A tmux session `planner` runs `claude` in `/srv/city/projects`. ttyd serves it on the internal network only; the web container proxies it to your browser after login.
- `/srv/city/projects/.mcp.json` registers the city MCP server, which calls the web container's API with a planner token.
- The container mounts only `/srv/city/projects` and its own home volume, and Claude Code's settings allow file access only under `/srv/city/projects`.
- `/srv/city/projects/CLAUDE.md` describes the planner's role: write small jobs with done criteria, review reports, merge only accepted branches.

A planning cycle:

1. Open the Planner page on the website and describe the project or the next goal.
2. The planner writes a batch of jobs: goal, context, done criteria, dependencies, capability and token budget for each.
3. The dispatcher runs the jobs while you are away.
4. In the next session, the planner lists reports that passed the first-pass review.
5. For each one it accepts (and merges the branch), sends it back with feedback, or splits it into new jobs.
6. Repeat until the project is done.

You can also accept, retry or split any job yourself on the Jobs page.

City MCP tools: `create_project`, `clone_repo`, `add_jobs`, `list_jobs`, `get_report`, `get_handoff`, `accept`, `retry(feedback)`, `split(jobs)`, `list_workers`, `pause_project`.

Rules that save the planner's quota:

- Plan in batches: one session that writes 20 jobs costs less than 20 small sessions.
- Ask workers for short structured reports, never long prose.
- Let a free worker check done criteria and run tests first, so Claude reviews only what passes.
- Never script the interactive session to run unattended. Automated Claude work goes through `claude -p` and the Agent SDK credit only.

**Changed 2026-12-10 (issue #27):** the admin can ask for work by opening a GitHub issue. Every hour the city reads the open issues of the city's repository opened by its owner, and nobody else's. A planner run files jobs for clear ones and asks the admin about vague ones. The work comes back as a pull request that the admin merges, then the planner deploys it.

## The city folder

The city, the planner and every worker can reach `/srv/city` and nothing else. Docker's own data lives there too, because rootless Docker keeps it in the `city` user's home.

```
/srv/city/
  app/                 the city's code: compose.yaml, Dockerfiles, images/, ops/, lock files
  settings.toml        allow_paid_workers, MAX_RUNNING, base_path, port, git host allowlist
  secrets/             db_password, session_key, git tokens, API keys (mode 600)
  workers/             one TOML file per worker
  projects/            the planner's working directory
    CLAUDE.md          the planner's instructions
    .mcp.json          the city MCP server
    <project>/
      repo/            main clone: pull and push here
      work/<job-id>/   git worktree for one job, branch job/<id>-<slug>
      logs/<job-id>/   progress log, HANDOFF.md history, reports
  backups/             nightly database dumps
  status/              local clone of the private status repo; reports queue here
  home/                HOME of the city user
    .local/share/docker/   rootless Docker data: images and volumes (PostgreSQL, Ollama models, logins)
```

How the limit is enforced:

- A normal Linux user `city` owns `/srv/city`, with `HOME=/srv/city/home`. A normal user, unlike a system user, gets the subordinate UID ranges rootless Docker needs.
- Rootless Docker runs as that user, so no container can get more rights on the VM than `city` has.
- Each container mounts only what it needs: a job container gets one worktree, one log folder and its worker's login volume; the planner gets `projects/`; only the dispatcher and the security service get the Docker socket.
- Root is used once, by the host setup script; after that, nothing in the city runs as root.

### Cloning a repository

Any project can start from a git URL. The city checks access first, clones into `projects/<name>/repo`, and keeps the token out of the repo.

From the website (Projects, New project):

1. Paste the URL, HTTPS (`https://github.com/you/site.git`) or SSH (`git@gitlab.com:you/site.git`).
2. Pick a credential: none for a public repo, a saved token, or a deploy key. The project name is filled in from the URL; change it if you like.
3. Press **Check**: the city runs `git ls-remote` and shows the branches, or a plain error (not found, access refused, host not allowed).
4. Press **Clone**: progress shows live. The city then detects the default branch and the framework, and proposes install, build and output-folder settings for previews.
5. Confirm those settings. The project starts paused; press **Start** when the planner may use it.

From the website terminal or SSH:

```bash
cd /srv/city/app
docker compose exec web city project clone <url> --name <name> [--branch <branch>] [--credential <name>]
```

From the planner: the `clone_repo` tool files the same request, which waits on the Projects page until you approve it.

Git credentials (Settings, Git credentials):

- **HTTPS token:** name, host, username and token. Stored in `secrets/` and passed to git by a credential helper, never written into the URL or `.git/config`.
- **SSH deploy key:** `city key create <name>`, or the Create key button, makes a key pair in `secrets/` and shows the public key to paste into the repo's deploy keys on GitHub or GitLab. Give it write access only if workers must push.
- Keep each token limited to the repos the city needs.

Safety rules for cloned code:

- Only hosts on the allowlist in `settings.toml` can be cloned (default: `github.com`, `gitlab.com`).
- Git hooks are off in every clone (`core.hooksPath` points to an empty folder).
- Install and build commands run as the `city` user inside the sandbox, never as root, and only after you confirm them.
- Before each new job, the city fetches the remote, so the job's worktree starts from the latest `main`.

Removing a project: **Archive** keeps its folder; **Delete** removes it after you type its name.

Git rules:

- One branch per job, `job/<id>-<slug>`, created with `git worktree add`.
- Workers push only to their own branch. The planner merges, or opens a merge request for you to approve.
- One limited token per repo, stored in `secrets/`: a GitHub fine-grained token or deploy key, or a GitLab project access token.
- On every git host, protect `main`: no direct pushes, no force-pushes.
- Snapshot the VM before long unattended runs.

## Website

One website, served by the city service, does everything. After deployment you need no other tool.

| Page | What you see | What you can do |
| --- | --- | --- |
| City (home) | Live status of every service and worker: up or down, transmitting or quiet, waiting and for what; the circle with the planner in the centre; cost badges; live job counts | Pause or resume the whole city; restart a service |
| Projects | Each project, its task graph and progress | Clone a repo from its URL or start empty, approve the planner's clone requests, fetch, pause, archive, delete |
| Jobs | Status, worker, handoff, progress log, report, diff and preview | Answer a job's questions, accept, retry with feedback, split, cancel, change priority |
| Workers | Cards with state, cost badge, quota and reset time, memory use | Build an image, log in, add, test, enable, disable, edit, remove |
| Planner | A live terminal on the planner's Claude Code session | Talk to the planner |
| Security | Open CVEs and test findings by severity, health checks, crash-drill results, last scan, last patch run, failed rollouts, next planned reboot | Scan now, patch now, run a test now, pause tests, approve a major upgrade, roll back a patch |
| Settings | Global limits, credentials, git tokens, git host allowlist, paid-worker lock | Change limits; unlock Paid workers (typed confirmation) |
| Logs | Container and worker logs | Search, download |

Built with FastAPI, Jinja templates and htmx. Live updates use Server-Sent Events. The planner terminal and worker logins use xterm.js over a WebSocket, which the web container proxies to ttyd inside the planner or login container.

### Live status of services and workers

The home page shows every service and every worker with its live state, refreshed every 2 seconds. Each card has a dot for its state, a word that says the same thing, and, for workers, a cost badge.

| Dot | Services | Workers |
| --- | --- | --- |
| Green, filled | Up and healthy | Working on a job |
| Green, hollow | Not used | Idle: waiting for a job |
| Amber | Starting, or the planner waiting for you | Waiting: for a quota reset (with its time), for memory, for your answer, or for another job |
| Red | Down, unhealthy, or restarting in a loop | Error: login expired, crashed, or failing its Test |
| Grey | Stopped on purpose | Disabled, or Paid and locked |

Each card also shows:

- **Traffic:** data sent and received per second. A card reads "transmitting" when data moved in the last 10 seconds, and its spoke on the map turns thick, with arrows.
- **Quiet time:** how long since the worker last wrote any output, so a stuck job stands out ("quiet for 6 min").
- **Current job and step,** time in the current state, and the reset time of a sleeping worker.
- **CPU and memory** against the container's cap, and restarts in the last 24 hours.
- **Last sign of life:** a service's last health check; for the status reporter, its last push to GitHub.

Clicking a card opens its live log, 24-hour charts of its state and traffic, and its actions: restart a service; test, enable or disable a worker.

The dispatcher reads `docker stats` and the health checks through the Docker API every 2 seconds, and the adapters log every step; the web container streams the result to the browser. One-minute averages are kept for 7 days. A service down, or a worker in error, for more than a minute puts a banner on every page and sends an incident report to the private status repo.

### Access through nginx

The website is public at `https://example.com/city/`, behind your nginx with SSL. The city listens on `127.0.0.1:3031` only, so nginx is the one way in.

- `base_path = "/city"` in `settings.toml`. Your `proxy_pass` has no path after the port, so nginx forwards `/city/...` unchanged; the city serves every page, API route, asset, WebSocket and cookie under `/city`.
- `/city` redirects to `/city/`.
- Live updates send `X-Accel-Buffering: no`, so nginx does not hold them back.

Your location block serves the pages as it is. The planner terminal also needs WebSocket headers, and long-lived connections need a longer timeout:

```nginx
location /city {
        proxy_pass http://127.0.0.1:3031;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 1h;
}
```

### Admin accounts and security

There is no sign-up page. Admins exist only if someone with a shell on the VM creates them:

```bash
sudo -u city -i
cd /srv/city/app
docker compose exec web city admin create <name>              # asks for the password twice
docker compose exec web city admin create <name> --generate   # prints a random 32-character password once
docker compose exec web city admin list
docker compose exec web city admin reset-password <name>
docker compose exec web city admin delete <name>
```

- **Password rule, enforced by the CLI:** at least 20 characters, with letters, digits and symbols. A weaker password is refused.
- **Storage:** Argon2 hashes only, never the password itself.
- **Sessions:** cookie marked `HttpOnly`, `Secure`, `SameSite=Strict`, `Path=/city`; it expires after 12 hours without activity.
- **Login throttling:** 5 failed attempts lock that account and that IP address for 15 minutes. Every attempt is logged.
- **Requests:** every form and API call checks a CSRF token. The terminal WebSocket accepts only a logged-in session from the same origin.
- **Why this matters:** the planner terminal is a real shell as the `city` user, so these rules are the city's front door. A second factor (TOTP) is a good later addition.

## Security and CVE patching

The `security` container scans the whole city every night, patches what it can patch safely, and lists the rest on the Security page. The VM patches its own Debian packages with unattended upgrades.

### What is scanned

Trivy runs nightly and after every rebuild.

| Target | How |
| --- | --- |
| VM packages (Debian 13) | Trivy reads the VM's package list, mounted read-only |
| City images: web, dispatcher, planner, security, workers | `trivy image` on each image |
| Python and npm dependencies | The lock files in `/srv/city/app` |
| Your projects (optional) | `trivy fs` on each repo; findings become jobs for the planner |

### Patch policy

| What | How it is patched | When |
| --- | --- | --- |
| Debian security updates on the VM, Docker Engine included | `unattended-upgrades`; `needrestart` restarts services; reboot at 04:30 when a kernel update needs one | Daily, automatic |
| Debian packages inside images, official base images (Python, PostgreSQL, Node, Ollama) | Rebuild with a fresh base image and `apt-get upgrade`, then the rollout below | Nightly, automatic |
| Third-party tools and libraries: Trivy, Claude Code, Codex CLI, Aider, Python and npm packages | Version bump in the lock file, then the rollout | After a 7-day cool-down; at once if a Critical CVE affects the installed version |
| Major versions: PostgreSQL 19, a new Python, breaking libraries | A job in the city's own project, `city`; only you approve and merge | Never automatic |

Why a cool-down: in March 2026 attackers used stolen credentials to publish a malicious Trivy release and to repoint the version tags of its GitHub Action. Waiting a few days before taking a new third-party release avoids most poisoned versions. Trivy itself is pinned to a checked version and updated under the same rule.

### Safe rollout

For every rebuilt image:

1. Push a pre-flight report to the private status repo (see Repositories and status reports).
2. Scan the new image; refuse it if it has more Critical or High CVEs than the running one.
3. Stop new job claims; running jobs hand off at their next step (`pause_reason = patching`).
4. Start a throwaway copy of the stack and run the city's smoke tests against it.
5. Replace services one at a time with `docker compose up -d <service>`, each waiting for its health check.
6. On any failure, return to the previous image, push an incident report and show it on the Security page.
7. Resume job claims.
8. Push the result report.

The security container also writes a nightly `pg_dump` to `/srv/city/backups` and keeps 14, so a bad patch can be undone.

### Hardening

These limit what an unpatched CVE can do:

- **Rootless Docker:** the Docker daemon and every container run as the unprivileged `city` user. A container escape gets no root access.
- **Locked-down containers:** read-only file systems, all Linux capabilities dropped, `no-new-privileges`, memory and process limits.
- **One way in:** only the web container publishes a port, `127.0.0.1:3031`, behind nginx and SSL. PostgreSQL sits on an internal network with no internet access.
- **Isolated jobs:** job containers see only their worktree, logs and login. They cannot reach the database or the Docker socket.
- **Secrets as files:** mounted under `/run/secrets`, never in environment variables or images.

## Crash tests and website security tests

A `tester` container breaks and probes the city on a schedule, the way a failure or an intruder would, and checks that it holds. The tests are plain scripts, so they cost nothing and give the same answer every time; a free worker joins only to triage findings and review new code.

### Schedule

| Test | What it does | How often |
| --- | --- | --- |
| Health checks | Containers healthy and not restarting in a loop, disk and memory headroom, backup younger than 26 hours, SSL certificate valid for 14 more days or longer, last status heartbeat pushed, only the expected ports (SSH, HTTP, HTTPS and any listed in expected\_ports) answering on the VM's public address | Every 15 minutes |
| Website checks | TLS settings (testssl.sh), security headers (HSTS, CSP, frame options), cookie flags, terminal, API and preview URLs refused without a session, nothing outside `/city` served by the city | Every 6 hours |
| Website passive scan | ZAP baseline scan of `https://example.com/city/`: it crawls the pages and checks headers, cookies and forms without attacking | Daily, 02:00 |
| Attack scan | ZAP full scan and Nuclei templates, plus login lockout, CSRF, session and path-traversal tests, against a throwaway copy of the stack with test data, never the live city | Weekly, Sunday 02:00 |
| Crash drills | One fault at a time, each with an expected outcome (below) | Weekly, Sunday 03:00 |
| Backup restore | Restores last night's dump into a throwaway database and checks it | Weekly |

### Crash drills

| Drill | Expected outcome |
| --- | --- |
| Kill a running job container | The lease expires, the job returns to Ready, and another worker finishes it from the handoff |
| Kill the dispatcher | Docker restarts it within a minute; no job is lost or run twice |
| Restart the database | Web and dispatcher reconnect; no job is lost |
| Push a job container past its memory cap | Only that container stops; the job returns to Ready |
| Fake a quota error from a worker | The worker sleeps until its reset; the job moves to another worker |
| Cut a worker's internet access | The job times out cleanly and returns to Ready |
| Block GitHub for the status reporter | Reports queue locally and go out once GitHub is back |
| Fill a test volume to 95% | A disk alert on the Security page and in a status report |
| Reboot the VM (monthly, off by default) | Everything returns by itself; shutdown and boot reports are pushed |

### Safety rules

- One fault at a time, only on the city's own containers. The VM is touched only by the monthly reboot drill, if you turn it on.
- No drill during a patch rollout. The dispatcher holds new jobs while an attack scan or a drill runs, to keep memory free.
- A pre-flight report goes to the status repo before the weekly drills; the result follows.
- If the city has not recovered 10 minutes after a fault, the tester stops, pushes an incident report, and drills stay off until you turn them back on.
- Attacks hit only the throwaway copy, on an internal network, so they can never lock you out or damage real data. The live site gets passive scans only, marked by their user agent.
- Pause tests on the Security page stops everything at once.

### Findings

- Every finding is stored with its severity and shown on the Security page.
- A High or Critical finding becomes a job in the `city` project, with the evidence attached. The planner assigns it, usually to a free worker, and only you approve the fix.
- Each week a free worker reviews the week's commits to the city's code for security mistakes (secrets, missing login checks, unsafe shell calls) and reports, without changing anything.

Each scanner (ZAP, Nuclei, testssl.sh) runs as a short-lived container started by the tester, and is scanned and patched like every other image.

## Repositories and status reports

The city uses two GitHub repositories. The public one holds the code anyone can run on their own VM; the private one holds this city's status reports, so you can see what happened on GitHub even when the city or the VM is down.

| Repository | Visibility | Holds | Written by |
| --- | --- | --- | --- |
| City code, for example `github.com/Titouan-Jouanot-Goupil/Agentopolis` | Public | The code, `compose.yaml`, Dockerfiles, `ops/` scripts, `settings.example.toml`, a README for starting your own city, and the MIT license | You, and the planner's merges once you approve them |
| City status, for example `github.com/<you>/<city-name>-status` | Private, one per city, readable only by its owner | `STATUS.md` and dated reports | The city's reporter, with a deploy key that can write to this repo only |

### Keeping the public repo clean

- Only `/srv/city/app` is in the public repo. Settings, secrets, worker files, projects, backups and status reports live elsewhere in `/srv/city`.
- Instance details (domain, base path, port) live in `/srv/city/settings.toml` and a git-ignored `.env`, never in a commit.
- A pre-push check runs `trivy fs --scanners secret` and blocks any push that contains a token, key or password.

### Status repo layout

```
STATUS.md                            current state, rewritten at every report
reports/2026/12/05-0400-patch-pre.md
reports/2026/12/05-0412-patch-post.md
reports/2026/12/05-0430-reboot.md
```

`STATUS.md` shows: the state (running, updating, rebooting, degraded or down), the last heartbeat time, what is happening now and its expected duration, the rollback plan, open Critical and High CVEs, and links to the last reports.

### When a report is pushed

| Event | Report |
| --- | --- |
| A commit of the city's code is pushed to the public repo | Version, commits, test results |
| Before anything that can stop the city or the VM: patch rollout, `docker compose up -d --build`, database migration, VM reboot, major upgrade | Pre-flight: what will happen, expected downtime, rollback plan, health of every service, last log lines |
| After that action | Result, duration, health, and any rollback |
| A failed health check or an automatic rollback | Incident: what failed, the logs around it, what the city did |
| Every 6 hours | Heartbeat: time and health of every service |

A heartbeat older than 7 hours in `STATUS.md` means the city or the VM is down.

### The reporter

- A small Python script in `ops/`, using only the standard library and git, run as the `city` user on the VM. It needs neither Docker nor the database, so it still works when they are broken.
- Two systemd units from the host setup script push a report when the VM starts and before it shuts down; a timer sends the heartbeat.
- Each report carries the last 100 lines of each service's logs, from `docker compose logs`, or from the journal when Docker itself is down.
- A redaction filter removes tokens, keys, passwords, cookies and email addresses. Reports keep only states, versions, counts and error lines: no project code, no job contents.
- If GitHub cannot be reached, reports queue in `/srv/city/status` and go out with the next push. Before a risky action, the city waits up to 2 minutes for the pre-flight push; if it fails, the action is postponed, unless it is a Critical security patch.

Setup, once:

```bash
sudo -u city -i
cd /srv/city/app
./ops/status.py init git@github.com:<you>/<city-name>-status.git   # creates a deploy key and prints its public part
# add that key to the private repo's deploy keys, with write access, then:
./ops/status.py test                                             # pushes a first report
```

## Deploying on the VM

With the code cloned from the public repository into `/srv/city/app`, deployment is one script run once as root, then `docker compose up -d`. Everything comes back by itself after a reboot. Anyone can follow the same steps to start their own city.

### 1. Host setup, once (as root)

```bash
git clone https://github.com/Titouan-Jouanot-Goupil/Agentopolis.git /srv/city/app
cd /srv/city/app
./ops/install-host.sh
```

The script lives in the repo, can be run again safely (each step checks whether it is already done), and does exactly this:

1. Installs Docker Engine and the Compose plugin from Docker's official apt repository, with `docker-ce-rootless-extras`, `uidmap` and `dbus-user-session`, then turns off the root Docker daemon, unless other containers on the VM already use it.
2. Creates the normal user `city` with `HOME=/srv/city/home`, and gives it `/srv/city`.
3. Delegates CPU, memory, IO and process limits to user services (`/etc/systemd/system/user@.service.d/delegate.conf`), so container limits work in rootless mode.
4. Runs `loginctl enable-linger city`, so the city's Docker starts at boot without anyone logging in.
5. Installs rootless Docker for `city` (`dockerd-rootless-setuptool.sh install`, then `systemctl --user enable docker`) and sets `XDG_RUNTIME_DIR` and `DOCKER_HOST` in its shell profile, so `sudo -u city -i` can drive Docker.
6. Turns on `unattended-upgrades` for Debian security updates and Docker's repository, with `needrestart` and a reboot at 04:30 when one is needed.
7. Adds a 4 GB swap file.
8. Installs the status reporter's units: a report when the VM starts, a report before it shuts down, and the 6-hourly heartbeat timer.

### 2. Start the city (as `city`)

```bash
sudo -u city -i
cd /srv/city/app
./ops/make-secrets.sh        # random db_password and session_key in /srv/city/secrets
./ops/status.py init git@github.com:<you>/<city-name>-status.git   # then add the printed deploy key, with write access
./ops/status.py test         # first report in the private repo
docker compose up -d --build
```

`compose.yaml`, in short:

```yaml
name: city

x-hardened: &hardened
  restart: unless-stopped
  read_only: true
  tmpfs: [/tmp]
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]

services:
  db:
    image: postgres:18
    restart: unless-stopped
    environment:
      POSTGRES_DB: city
      POSTGRES_USER: city
      POSTGRES_PASSWORD_FILE: /run/secrets/db_password
    volumes: [pgdata:/var/lib/postgresql]     # PostgreSQL 18 images mount here
    secrets: [db_password]
    networks: [internal]
    healthcheck: {test: ["CMD", "pg_isready", "-U", "city"], interval: 10s}
    mem_limit: 512m

  web:
    <<: *hardened
    build: .
    command: city web --port 3031 --base-path /city
    ports: ["127.0.0.1:3031:3031"]
    depends_on: {db: {condition: service_healthy}}
    secrets: [db_password, session_key]
    networks: [internal, front]
    mem_limit: 384m

  dispatcher:
    <<: *hardened
    build: .
    command: city dispatcher
    volumes:
      - /srv/city/projects:/srv/city/projects
      - /srv/city/workers:/srv/city/workers:ro
      - ${XDG_RUNTIME_DIR}/docker.sock:/var/run/docker.sock
    depends_on: {db: {condition: service_healthy}}
    secrets: [db_password]
    networks: [internal]
    mem_limit: 256m

  planner:
    build: ./images/planner
    restart: unless-stopped
    volumes:
      - /srv/city/projects:/srv/city/projects
      - planner-home:/home/planner
    networks: [internal, egress]
    mem_limit: 1g

  ollama:
    image: ollama/ollama
    restart: unless-stopped
    volumes: [ollama:/root/.ollama]
    networks: [internal, egress]
    mem_limit: 4g

  security:
    <<: *hardened
    build: ./images/security
    command: city-security run              # nightly scan, patch, rollout, backup
    volumes:
      - ${XDG_RUNTIME_DIR}/docker.sock:/var/run/docker.sock
      - /srv/city/app:/srv/city/app
      - /srv/city/backups:/srv/city/backups
      - /var/lib/dpkg:/host/var/lib/dpkg:ro
      - /etc/os-release:/host/etc/os-release:ro
      - trivy-cache:/cache/trivy
    secrets: [db_password]
    networks: [internal, egress]
    mem_limit: 768m

  tester:
    <<: *hardened
    build: ./images/tester
    command: city-tester run              # health checks, web scans, crash drills on schedule
    volumes:
      - ${XDG_RUNTIME_DIR}/docker.sock:/var/run/docker.sock
      - /srv/city/app:/srv/city/app:ro
    secrets: [db_password]
    networks: [internal, egress]
    mem_limit: 512m

networks:
  internal: {internal: true}   # no internet: db lives only here
  front: {}
  egress: {}

volumes: {pgdata: {}, planner-home: {}, ollama: {}, trivy-cache: {}}

secrets:
  db_password: {file: /srv/city/secrets/db_password}
  session_key: {file: /srv/city/secrets/session_key}
```

Job containers are not in this file: the dispatcher starts one per job from the worker's image, read-only, with no capabilities, a memory cap, and the `egress` network only.

### 3. nginx, SSL and the first admin

Put the location block from Website, Access through nginx, in your `example.com` server block. Your SSL certificate stays as it is; if the site has none yet, `certbot --nginx -d example.com` adds one.

```bash
sudo nginx -t && sudo systemctl reload nginx
sudo -u city -i
cd /srv/city/app && docker compose exec web city admin create <your-name> --generate
```

Store the printed password in your password manager. Open `https://example.com/city/`, log in, and log the workers in from the Workers page.

### 4. First tests on the VM

- [ ] `docker compose ps` shows db, web, dispatcher, planner, ollama, security and tester running and healthy.
- [ ] `https://example.com/city/` shows the login page over HTTPS.
- [ ] `city admin create` refuses a 19-character password, and one with no symbol.
- [ ] 5 wrong passwords lock the login for 15 minutes.
- [ ] The planner terminal opens through nginx (the WebSocket works).
- [ ] Settings shows `allow_paid_workers = false`.
- [ ] Workers: add Codex and the local model; both pass Test and show a green Free badge.
- [ ] Projects: clone a public repo from its URL, then a private one with a deploy key; a URL on a host outside the allowlist is refused.
- [ ] Projects: create an empty project `sandbox`; ask the planner for 3 small jobs; all 3 reach Accepted, each in its own container.
- [ ] Disable a worker mid-job: another worker finishes the job from its handoff.
- [ ] Run `sudo reboot` mid-job: after boot every container returns by itself, the job finishes, and the status repo shows a shutdown report and a boot report.
- [ ] Add a worker file with `class = "paid"`: the city refuses it while the lock is closed.
- [ ] The Security page shows a first scan of the VM, the images and the lock files.
- [ ] `docker compose exec security city-security patch --now` pushes a pre-flight report, rolls out every image, and pushes the result; all services come back healthy.
- [ ] `docker compose exec tester city-tester run --all --now` passes every drill and scan, with pre-flight and result reports in the status repo.
- [ ] Remove the HSTS header in a test build: the next website check reports it.
- [ ] Stop Docker (`systemctl --user stop docker`): the next heartbeat still reaches the status repo and shows the services down.
- [ ] A test commit containing a fake token is refused by the pre-push check.
- [ ] Logged out of GitHub, the status repo is not visible; the code repo is.

Updating the city later: commit in `/srv/city/app` and push to the public repository; the secret check runs first and a report goes to the status repo. Then `docker compose up -d --build`, which pushes its own pre-flight and result reports. Running jobs pause with a handoff and resume. Another city updates the same way, with `git pull` instead of a commit.

## Tech stack

All Python and all free, apart from the Claude Pro subscription.

| Layer | Choice |
| --- | --- |
| Machine | Debian 13 VM, always on: 6 vCPU, 9 GB RAM, no GPU; code, data and tests all on it |
| Runtime | Docker Engine with Compose, rootless as the `city` user; lingering on, `restart: unless-stopped` |
| Services | `web`, `dispatcher`, `db`, `planner`, `ollama`, `security`, plus one container per job |
| Language | Python 3: FastAPI, Uvicorn, asyncio |
| Database | PostgreSQL 18, official image, internal network only |
| Public access | nginx with SSL at `https://example.com/city/`; `web` on `127.0.0.1:3031`, `base_path = "/city"` |
| Admin accounts | Created from the CLI only; Argon2 hashes, 20+ character passwords, login throttling |
| Website | Jinja templates, htmx, Server-Sent Events, xterm.js and ttyd terminals |
| Planner | Claude Code in tmux, plus the city MCP server (Python MCP SDK) |
| Agent CLIs | Claude Code, Codex CLI, Aider, each in its own worker image |
| Local models | Ollama container, CPU only, one small model |
| Security | Trivy (pinned), `unattended-upgrades`, `needrestart`, nightly rebuild with rollout and rollback |
| Worker files | TOML, reloaded on change |
| Testing | ZAP, Nuclei and testssl.sh in short-lived containers; Python health checks and crash drills |

## Getting started on the VM

About 30 minutes of setup by hand; then Claude Code builds the city phase by phase in `/srv/city/app`. Phase 1 later turns steps 1 to 3 into `ops/install-host.sh`. Take a VM snapshot before you start. Every step can be run again safely: what is already done is skipped.

### Sharing the VM with other projects

The VM does not need to be empty. The city's rootless Docker is a separate daemon from the root one: neither sees the other's containers, and the `city` user cannot read other projects' files.

- **Root Docker:** if other projects use it, keep it running and skip the `disable` line in step 1.
- **Memory:** other containers take part of the 9 GB. The dispatcher's free-memory check counts them, but lower `MAX_RUNNING`, and skip the local model if the city cannot count on about 7 GB.
- **Reboots and Docker updates:** the automatic reboot at 04:30 and Docker Engine updates also restart the other projects' containers. If they cannot take that, set `Unattended-Upgrade::Automatic-Reboot "false"`; the Security page then shows "reboot needed" and you reboot by hand.
- **Ports:** the city needs only `127.0.0.1:3031`; check it is free with `ss -ltn | grep 3031`. List the other projects' public ports in `expected_ports` in `settings.toml`, or the tester's health check reports them.
- **Scans:** the VM scan covers every package on the VM, so it also reports CVEs that affect the other projects. The city patches only its own images and never touches other containers.

### 1. Docker and system packages (as root)

```bash
apt update
apt install -y git curl ca-certificates uidmap dbus-user-session systemd-container tmux python3 python3-venv nodejs npm
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian trixie stable" > /etc/apt/sources.list.d/docker.list
apt update
apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin docker-ce-rootless-extras
# Only if no other project on this VM uses the root Docker daemon:
# systemctl disable --now docker.service docker.socket
```

### 2. The city user (as root)

```bash
mkdir -p /srv/city
id city >/dev/null 2>&1 || useradd --create-home --home-dir /srv/city/home --shell /bin/bash city
chown city:city /srv/city && chmod 700 /srv/city   # never chown -R: it would break Docker's volume files
loginctl enable-linger city
mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' > /etc/systemd/system/user@.service.d/delegate.conf
systemctl daemon-reload
```

### 3. Rootless Docker (as `city`)

Open a real login session for `city`: a plain `sudo -u city` does not start the user's systemd, which rootless Docker needs.

```bash
machinectl shell city@
systemctl --user is-enabled docker >/dev/null 2>&1 || dockerd-rootless-setuptool.sh install
systemctl --user enable --now docker
docker run --rm hello-world
```

If the setup tool complains about `/etc/subuid`, add `city:100000:65536` to `/etc/subuid` and `/etc/subgid` as root, then run it again.

### 4. The two GitHub repositories

On GitHub, create `Agentopolis` (public, with the MIT license and a README) and `<city-name>-status` (private, with a README). Then, as `city`:

```bash
[ -f ~/.ssh/city_code ] || ssh-keygen -t ed25519 -N "" -f ~/.ssh/city_code
grep -qx 'Host github-city' ~/.ssh/config 2>/dev/null || cat >> ~/.ssh/config <<'EOF'
Host github-city
  HostName github.com
  User git
  IdentityFile ~/.ssh/city_code
EOF
chmod 600 ~/.ssh/config
cat ~/.ssh/city_code.pub
```

Stop here: on GitHub, open Agentopolis, Settings, Deploy keys, Add deploy key, paste that line and tick Allow write access. Then:

```bash
ssh -T github-city     # must answer "Hi Titouan-Jouanot-Goupil/Agentopolis! You've successfully authenticated"
[ -d /srv/city/app/.git ] || git clone github-city:Titouan-Jouanot-Goupil/Agentopolis.git /srv/city/app
git -C /srv/city/app config user.name "<your name>"
git -C /srv/city/app config user.email "<your GitHub noreply address>"   # GitHub, Settings, Emails
```

If the repo was created empty, git warns that you cloned an empty repository; that is fine. Run `git -C /srv/city/app switch -c main` so the first push creates `main`, and Claude Code adds the MIT `LICENSE` and the README in phase 1.

The status repo gets its own key in phase 1, from `./ops/status.py init`.

### 5. Claude Code (as `city`)

```bash
npm config set prefix ~/.npm-global
grep -q 'npm-global/bin' ~/.bashrc || echo 'export PATH=$HOME/.npm-global/bin:$PATH' >> ~/.bashrc
source ~/.bashrc
npm install -g @anthropic-ai/claude-code     # a rerun updates it
env | grep ANTHROPIC_API_KEY || echo "OK: no API key set"
```

### 6. The plan in the repo

Export this doc to Markdown and save it as `PLAN.md` in the repo. Keep `example.com` in it: the repo is public, so your real domain goes in `settings.toml` later, never in a commit.

```bash
scp PLAN.md <you>@<vm-address>:/tmp/PLAN.md                               # from your computer
cp /tmp/PLAN.md /srv/city/app/PLAN.md                                    # on the VM, as city (no sudo)
```

Running this again replaces `PLAN.md` in the repo with the newly exported version, so commit any edits you made to it on the VM first.

### 7. Start Claude Code on phase 1

```bash
machinectl shell city@
systemd-run --user --scope tmux new -A -s build   # a tmux session that survives logout
cd /srv/city/app
claude          # log in with your Claude Pro account, never with an API key
```

To leave without stopping the work, press Ctrl+B, then D, and close the terminal. To come back later: `machinectl shell city@`, then `tmux attach -t build`. A conversation you closed can be reopened with `claude --continue` in `/srv/city/app`. Claude Code waits at each permission prompt, so check back to approve commands, or allow the routine ones (tests, git, `docker compose`) with `/permissions`.

First message:

```
Read PLAN.md: it is the full design of Agentopolis, which you will build in this repo (/srv/city/app) on this Debian 13 VM. Rootless Docker and the city user are already set up by hand ("Getting started on the VM").
1. Write CLAUDE.md with the rules that must never break: Python only; everything under /srv/city; everything runs in rootless Docker; nothing that can cost money (no API keys, cost class required on every worker); this repo is public, so no secrets, no real domain and no instance settings in it; admins created only from the CLI with 20+ character passwords; served on 127.0.0.1:3031 under /city.
2. Propose the repo layout and the module list, then wait for my OK.
3. Build phase 1 only, with tests, and stop when its "Done when" passes. List every command I must run as root (nginx, systemd units).
4. Add an MIT LICENSE file (Copyright (c) 2026 Titouan Jouanot-Goupil) and a short README that says how to start your own city.
5. Commit and push with git push -u origin main.
```

After that, one phase per session: when its test passes, commit and push, type `/clear`, then ask for "phase N of PLAN.md". Root steps stay with you: Claude Code writes the files into the repo and lists the commands to run.

## Build roadmap

Ten phases, each tested on the Debian 13 VM before the next one starts.

Start with Getting started on the VM. Then build one phase per session with Claude Code in `/srv/city/app`: run the phase's test, commit and push to the public repository, then start the next one.

1. **VM, Docker and skeleton.** `install-host.sh`, `compose.yaml` with `db` and `web`, the MIT LICENSE and the README, the admin CLI, the login page, the status reporter with its private repo, the nginx location under `/city`.
   - Done when: `https://example.com/city/` shows the login page, and comes back by itself after `sudo reboot`.
2. **Database, projects and one worker.** Tables, the `SKIP LOCKED` claim, the dispatcher starting job containers, the Codex or local-model worker image, the Projects page with cloning from a URL.
   - Done when: a job created on the website runs in its own container and writes a report.
3. **Workers page and cost classes.** Worker files with reload, login containers, Test, Enable, Disable and Remove, badges, the Paid lock.
   - Done when: adding or removing a worker takes under a minute, and a Paid file is refused.
4. **Planner container.** tmux, ttyd, the website terminal through nginx, the city MCP server, `CLAUDE.md`.
   - Done when: the planner creates 5 jobs from the website terminal and accepts or retries them.
5. **Leases, quotas and reboot recovery.** Leases, quota detection, sleeping workers, memory checks, recovery on start.
   - Done when: killing a job container, hitting a quota and rebooting the VM mid-job all end with the job finished by a worker.
6. **Handoffs.** Progress log, 85% reserve, `HANDOFF.md`, a commit per step, the pickup check.
   - Done when: one job passes between two different providers and still meets its done criteria.
7. **Security service.** Trivy scans, nightly rebuilds, cool-down rules, rollout and rollback, backups, the Security page, `unattended-upgrades` on the VM.
   - Done when: an outdated base image is found, rebuilt and rolled out overnight, and a deliberately broken image is rolled back with no downtime for the website.
8. **Tester.** Health checks, website checks and scans, attack scans on a throwaway copy, crash drills, backup restore tests, findings turned into jobs.
   - Done when: every crash drill passes twice in a row, and a header removed on purpose is reported within 6 hours.
9. **City map and job views.** Live status of services and workers, the circle, task graphs, previews, questions waiting for you.
   - Done when: you can follow a whole run from the website without a shell, and a stopped container turns red within 10 seconds.
10. **First real project: your website.** New sections, new information, and copy that reads less AI-made.
    - Done when: the new sections are merged, every fact in them comes from you, and no paid worker was used.

### First project: your website

The first target is the Leboncoin section of your website, which helps people buy computers for their studies or for gaming. The site is already well built and needs targeted changes. The section carries two messages: buying on Leboncoin usually costs less than buying from a specialist store, and a buyer should test the computer with diagnostic software before paying. The planner decides the final split; this is a likely starting point.

1. **Inventory** (cheap): list every page, section and block of copy, with links. Output: a content map.
2. **Style audit** (cheap): mark AI-sounding patterns page by page, such as generic openers, stacked adjectives, vague claims, the same three-item rhythm everywhere. Output: a one-page house style guide.
3. **Questions for you:** one list per new section. These jobs stay `waiting_input` until you answer on the Jobs page, because workers must not invent facts about you or your work.
4. **One job per new section:** write the copy from your answers and build it in the site's existing HTML and CSS, on its own branch.
5. **One rewrite job per existing page,** following the style guide.
6. **Review jobs:** a fact check of every claim about Leboncoin against a cited source, links, mobile layout, spelling and a style-guide check, before the planner merges.

Content for the Leboncoin section:

- **Price comparison:** a few example machines (a student laptop, a mid-range gaming PC), each with a used price range and the new price at a specialist store, dated and sourced. The copy says "usually", never "always". Leboncoin prices come from you or from checks done by hand.
- **Testing before paying:** what to test, with which tool, for how long, and which result means walk away. Candidate tools, to be confirmed by the fact check: CPU-Z and GPU-Z (specs match the listing), CrystalDiskInfo (disk health), HWiNFO (temperatures under load), a short OCCT stress test (stability), Windows Memory Diagnostic or MemTest86 (RAM), `powercfg /batteryreport` on Windows laptops (battery wear), a dead-pixel screen test, keyboard and port checks.
- **A USB test kit:** the portable versions of those tools on one stick, so the test takes minutes at the seller's place.

Previews: the city shows each job's version of the site at `https://example.com/city/preview/<job-id>/`, behind the same admin login, so you see a change before the planner merges it. Your site uses a framework with a build step, so the city installs dependencies and runs the build in the job's worktree, then serves the built files. A build counts toward `MAX_RUNNING`, because it uses memory like a worker.

Workers write about buying on Leboncoin; they never scrape Leboncoin listings, which its terms likely forbid.

## Risks and open questions

| Risk | Mitigation |
| --- | --- |
| Free tiers shrink or disappear, as the free Gemini CLI login did in June 2026 | Adapters are separate images; the local model is the fallback that never runs out |
| A worker that costs money slips in | Cost class required in every file, unknown means Paid, three locks, red badge |
| Rotating accounts or scripting chat websites breaks providers' terms and can get accounts banned | Official CLIs and free API tiers only, one account per provider |
| 9 GB of RAM and no GPU limit parallel work | Memory checked before each start, a cap on every container, one small local model, 4 GB swap |
| Weak free models produce wrong work that looks right | First-pass reviewer runs tests; the planner reviews before accepting |
| The planner's Pro limits become the bottleneck | Batch planning, short reports, free first-pass review |
| The website terminal is a shell in the planner container | Only nginx with SSL reaches it; CLI-created admins, 20+ character passwords, Argon2, login lockout, CSRF checks |
| An agent damages files or repos | Rootless containers that mount only their job's folder, worktrees, protected `main`, VM snapshots |
| New CVEs in the VM, the images or the libraries | Nightly scans, automatic patches, hardened rootless containers |
| A poisoned release of a tool the city updates, as happened to Trivy in March 2026 | 7-day cool-down on third-party updates, pinned versions, a scan before every rollout |
| A patch breaks the city | Status report first, smoke tests on a throwaway stack, one service at a time, automatic rollback, nightly database backups |
| A token or password ends up in the public repo | Instance files outside `app/`, `.gitignore`, a secret scan before every push |
| A status report leaks something sensitive | Private repo, redaction filter, reports keep only states, versions, counts and error lines |
| GitHub is unreachable when a report is due | Reports queue locally; risky actions wait up to 2 minutes for the pre-flight push, except Critical security patches |
| A crash drill causes a real outage | One fault at a time, pre-flight report, automatic stop and incident report if the city has not recovered within 10 minutes |
| Security scans lock you out or damage data | Attacks run only against a throwaway copy; the live site gets passive scans only |

Open questions:

- Which framework does your website use, what is its build command, and which folder holds the built files?
- Where will your website's repo be cloned from, and with which limited token?
- Is the site's copy in French? Workers will write in the site's language.
- Which example machines and prices do you trust for the comparison?

## Sources

- [Use the Claude Agent SDK with your Claude plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-plan) (Anthropic)
- [Use Claude Code with your Pro or Max plan](https://support.claude.com/en/articles/11145838-using-claude-code-with-your-pro-or-max-plan) (Anthropic)
- [Using Codex with your ChatGPT plan](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan) (OpenAI)
- [Gemini CLI: quotas and pricing](https://geminicli.com/docs/resources/quota-and-pricing) (Google)
- [Gemini CLI pricing after the June 2026 change](https://www.tembo.io/blog/gemini-cli-pricing) (Tembo)
- [Install Docker Engine on Debian](https://docs.docker.com/engine/install/debian/) (Docker)
- [Rootless mode tips: start at boot, lingering, cgroup delegation](https://docs.docker.com/engine/security/rootless/tips/) (Docker)
- [postgres official image: PGDATA and volume path in 18+](https://hub.docker.com/_/postgres) (Docker Hub)
- [CVE-2026-33634: compromised Trivy release, March 2026](https://www.rapid7.com/db/vulnerabilities/cve-2026-33634/) (Rapid7)
