# Workers

Terms of use of each worker, with sources: [docs/WORKER-TERMS.md](WORKER-TERMS.md).
How to add a new kind of worker or update a worker's CLI: [docs/ADDING-A-WORKER.md](ADDING-A-WORKER.md).

A worker is one TOML file in `/srv/city/workers/`. The **Workers** page (`/city/workers`) writes these files for you, and you can also edit them by hand: either way the dispatcher picks up a new, changed or deleted file within seconds, with no restart (at once when the website saved it, through `NOTIFY`; every 5 seconds otherwise). A deleted file's worker becomes `removed` and keeps its history.

```toml
# /srv/city/workers/local-model.toml
name         = "Local model (Qwen2.5-Coder 3B)"
adapter      = "aider"             # aider | codex | antigravity | copilot | kiro | grok | claude (claude and command: later phases)
capabilities = ["cheap", "code"]
# Optional: 1-100; higher ranks are stronger (default 50).
# rank = 50
# Optional: reserve capabilities listed above (empty by default).
# save_for = []
max_running  = 1
enabled      = true
network      = "models"            # models (ollama only) | egress (internet) | none

[cost]
class = "free"                     # free | included | paid: required

[model]
name        = "ollama_chat/qwen2.5-coder:3b"
endpoint    = "http://ollama:11434"
edit_format = "whole"

[limits]
job_minutes = 45                   # the container is stopped after this
reset       = "backoff"            # after a quota error with no time in it: from_error | daily | monthly | backoff
# reset_time = "07:00"             # with reset = "daily": when the quota resets, UTC
```

The optional `rank` key is an integer from 1 to 100 (default 50; higher is stronger). The optional `save_for` key is a list of capabilities also listed in `capabilities`, empty by default.

The optional `[cost] equivalent_usd_per_million_tokens` key (a number `>= 0`) lets the admin supply a reference price from the provider's public pricing page. The worker's page uses it to show a potential cost for the last 30 days of token usage. It is an estimate, not a bill; the city never connects to a pricing API.

The time in a quota error always wins; `daily` suits providers with a daily quota (most free API tiers); `monthly` those whose quota resets on the 1st at 00:00 UTC (Copilot): the worker sleeps until then, with a test request at least every 8 days; `from_error` and `backoff` both fall back to the back-off.

## The Workers page

- **Cards:** each worker's state (a dot and a word: working on job N, idle, sleeping until, disabled, locked, error), its cost badge, capabilities, rank, saved capabilities, jobs running, last Test and, for Codex, whether it is signed in. Refreshed every 3 seconds. A sleeping worker's page says why and until when (UTC), and when its quota resets. If an automatic rebuild of a stale worker image fails, the failure and a link to its patch run appear on the card and the worker's page.
- **Add a worker:** pick an adapter (or start from a proposal), fill the form: when its quota comes back, and whether it works only on audit days, are there too. Set rank from 1 to 100 (higher is stronger) and optionally choose `save_for` capabilities from the capabilities selected above. Before you save, a preview shows the exact file, its badge and the state it will get (for example "Locked" for a Paid worker). The file is written atomically, mode 660; an existing file is never replaced.
- **Test:** the dispatcher starts the worker's image once, with no project folder. It checks the CLI starts, the login, the model and the quota. Aider workers are asked "What is 17 + 25?". Codex workers must read a random code from a file with a shell command, with the worker's own sandbox setting, as a job would: a plain question passed even when every command failed (for example without `codex-code-mode-host` in the image). The local model is asked through Ollama directly (about 30 seconds on a CPU without AVX2), other models through the CLI. The answer and the output show on the worker's page.
- **How to log in again:** every worker page that needs a login shows its adapter's numbered steps (from `city/workers/login_steps.py`, the procedures that worked), the date of the last successful Log in and of the last passing Test, and a warning when the last test or job says the worker is not signed in.
- **Log in** (Codex): a one-off container of the worker's image runs `codex login --device-auth` with the worker's own Docker volume (`city_login-<file name>`) on `/login`. The page shows the link and the one-time code: open it on any device and sign in with the free ChatGPT account made for the city. Device code sign-in must be allowed in that account's security settings. **Log out** deletes the volume. Token-shaped text in the output is hidden.
- **Log in** (Antigravity): a one-off container runs `antigravity login --no-browser` with the worker's own volume on `/login` as the CLI's home; the CLI keeps its Google token in a plain file there (`~/.gemini/antigravity-cli/antigravity-oauth-token`, no keyring). The page shows a link to the Google sign-in page and a box: sign in with the free Google account made for the city, then paste the authorization code Google shows (or the whole address it sends you to) and press **Send the code**. The dispatcher writes it into the running login container (`/tmp/signin-code`), where the adapter types it into the CLI. The code works for a few minutes and only for that sign-in. The Antigravity CLI needs a CPU with PCLMUL and AVX2: on a VM, set the CPU type to `host`. Its free plan has a weekly limit; after a failed run the adapter runs `antigravity usage` and, at 0% left, puts the worker to sleep until the reset time it shows. Example file: `ops/workers/antigravity-free.toml`.
- **Log in** (Copilot): a one-off container runs `copilot login --device-code` with the worker's own volume on `/login` as `COPILOT_HOME`; the city writes `settings.json` there with `storeTokenPlaintext = true`, so the OAuth token is kept in `config.json` (no keyring). The page shows https://github.com/login/device and the one-time code. Use a GitHub account on Copilot Free with no payment method (or a Copilot budget of $0): Copilot bills per use since June 2026. The adapter refuses `GH_TOKEN`, `GITHUB_TOKEN`, `COPILOT_GITHUB_TOKEN` and `COPILOT_PROVIDER_*` (a token or a custom provider could bill), turns auto-update off, and checks the saved login itself, because the CLI exits 0 when signed out. Token counts come from `--usage-output-file`. The Free plan's allowance is not published: a quota stop is read from the CLI's words, then the worker backs off. Example file: `ops/workers/copilot-free.toml`.
- **Log in** (Kiro): a one-off container runs `kiro-cli login --license free --use-device-flow` with the worker's own volume on `/login` as the CLI's home (the login is a SQLite file there, no keyring). The page shows the view.awsapps.com link and the code: check the code, sign in with a free AWS Builder ID made for the city, approve. The adapter turns off the CLI's automatic updates and telemetry, refuses `KIRO_API_KEY` (the paid headless path) and AWS credentials, and runs `kiro-cli chat --no-interactive --trust-all-tools` in the job container. The free plan (KIRO FREE) has a monthly credit allowance: after a failed run the adapter runs `/usage` ("Credits (x of 50 covered in plan)", "resets on <date>") and sleeps the worker until that date when it is used up. Example file: `ops/workers/kiro-free.toml`.
- **Log in** (Grok): a one-off container runs `grok login --device-auth` with the worker's own volume on `/login` as the CLI's home (the login is `~/.grok/auth.json`). The page shows a cursor.com link: open it in a browser signed in to the free Grok account for the city and approve. On 2026-12-14 that page only showed the install command and the sign-in never finished; the fallback is to sign in with the Grok CLI on your own computer (`curl -fsSL https://x.ai/cli/unified/install.sh | bash`, then `grok`), then give the planner the content of `~/.grok/auth.json`, which it copies into the worker's volume (`city_login-<file name>`, owner 10001, mode 600). That login is then shared with your computer: if Grok renews it on one side, the other may need a new sign-in. The adapter refuses `XAI_API_KEY`, `GROK_API_KEY`, `CURSOR_API_KEY` and AWS credentials (the CLI's `bedrock` mode runs on an AWS account), runs `grok -p ... --always-approve --output-format json` in the job container, reads tokens from the JSON, and after a failed run reads `grok usage` ("Plan: Free", "Usage: N%", "Next reset: <date>"): at 100% the worker sleeps until the reset. Example file: `ops/workers/grok-free.toml`.
- **Log in** (Claude, audit days): the `claude` adapter runs unmodified Claude Code on the admin's own Claude subscription. Log in runs `claude setup-token` under a pseudo-terminal: the page shows the claude.ai link and a box; sign in with your own Claude account and paste the code; the long-lived token goes into the worker's own volume (`oauth-token`, mode 600), never into logs (token-shaped text is hidden) and is passed to runs as `CLAUDE_CODE_OAUTH_TOKEN`. The adapter refuses ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, ANTHROPIC_BASE_URL and the Bedrock/Vertex/Foundry switches; its cost class must be `included`. With `only_during = "audit"` in its file the worker claims jobs only while an audit day's window is open (from that day's audit run until midnight UTC), first in line (rank 1). Usage-limit messages are quota stops. Example file: `ops/workers/claude-pro.toml`.
- **Enable / Disable:** rewrites only the `enabled` line of the file, keeping comments. A disabled worker takes no new job; a job it is running gets a STOP file, finishes its current step and hands off (see Handoffs).
- **Edit the file:** the raw TOML, checked before it is saved, and refused if the file changed since you opened it. `rank` must be a whole number from 1 to 100; every `save_for` entry must also be in `capabilities`.
- **Claim order:** the dispatcher visits workers by ascending rank, then slug. A worker always claims jobs for capabilities in `save_for`; it holds other capabilities while a weaker enabled worker is idle or working, past `available_at`, and has a free slot at the start of the tick. Sleeping, disabled, locked and error workers do not hold jobs back. The dispatcher logs the capabilities it held back once per tick.
- **Capabilities:** the **Capabilities** tab (`/city/workers/capabilities`) shows each worker's rank and `save_for` list, and has one row per configured non-drill worker with columns for `code`, `research`, `long_context`, `hard` and `cheap`. Each cell shows the saved checkbox state, counts for runs, accepted jobs, first-try acceptances, jobs with more than one attempt, failures and average attempts, the median run time, and a recommendation badge. Each capability header shows the median across workers. Times use per-attempt event durations from `started` to `report` or `failed` when available, otherwise the job's `started_at` to `finished_at`; minutes are rounded to one decimal. Attempts under 10 seconds and quota, handoff and unreachable stops are excluded. The table scrolls horizontally on narrow screens.
- Recommendations need three finished jobs. Keep (or add when absent) means at least 70% first-try acceptance and at most 20% failures; remove means acceptance below 40% or failures at least 50%; otherwise watch. Fewer than three finished jobs shows not enough data. A worker with timing data more than twice the capability median (when at least two workers have data) gets a slow tag; speed caps keep/add at watch, while an accuracy remove still wins. More than four times the capability median, or over 80% of its `job_minutes` limit, means remove (too slow). When speed and accuracy differ, the more cautious recommendation wins. A missing capability with no history has no badge. **Apply recommendations** changes only that row's checkboxes; **Save** writes only its capability list to the worker TOML and keeps its other keys and comments.
- The page warns when ready or retrying jobs ask for a capability that no enabled, non-drill worker has, and lists the job IDs. History is grouped by final worker and capability; ideas, drills, queued jobs and running jobs are excluded. Quota and handoff outcomes do not count as failures.
- **Remove:** deletes the file (and, if ticked, the saved login). The history stays.
- **Usage and billing panel:** each worker's page shows token totals (last 24 h, 7 days, 30 days and since the last quota reset), the last quota stop time, when the quota resets, a link to the Usage page, provider-specific steps and links to check usage, one sentence on billing risk per adapter, and an optional potential cost. Sources for all provider facts are in `docs/WORKER-BILLING.md`. The potential cost multiplies the last 30 days of tokens by `[cost] equivalent_usd_per_million_tokens` (optional; must be `>= 0`); when the key is absent the panel explains how to set it. It is labelled as an estimate, not a bill.

Test and login run as `worker_tasks`, like git tasks: the website files one, the dispatcher runs it in a hardened container (user 10001, read-only, no capabilities, memory cap) and streams its output to the page. At most one test and one login per worker are open at a time, and a running one can be cancelled.

## Cost classes and the Paid lock

| Class | Badge | What the city does |
|---|---|---|
| `free` | Free (green) | Runs normally |
| `included` | Included in Pro (blue) | Runs; sleeps when the allowance is used up |
| `paid` | Paid (red) | Refused unless all three locks are open |

A file with no `[cost] class`, or one the city does not know, or that is not valid TOML, is treated as **paid**. The badge shows on the worker's card, in the Add worker preview and on every job the worker touched.

The three locks, all needed:

1. `allow_paid_workers = true` in `/srv/city/settings.toml` **and** PAID typed on the Settings page. The website can't write that file. Since 0.9.7 the planner can, as it can the worker files and, through Docker, the database. For the planner, these locks hold through its rules (never anything that can cost money), not through what it is able to do. A dispatcher that starts with `allow_paid_workers = false` clears the typed confirmation, so turning it back on needs PAID again.
2. `i_accept_charges = true` in the worker's own file.
3. `monthly_cap_eur` in the worker's own file. The city records what each paid run reports it cost, and locks the worker when this month's total reaches the cap. A paid run that reports no cost counts as the whole cap, so an unknown cost stops the worker. A paid worker runs one job at a time, and the locks and the spend are checked again, fresh, right before every start. A locked paid worker cannot even be tested.

Aider reports its cost in USD; the city records the same number of euros, which overcounts a little. The cap limits what the city tracks: also set a limit at the provider.

## Adapters

The adapter (`python -m city.adapters`, the entry point of every worker image) has four modes. **run** (a job) reads `/logs/job.json`, sets the job's branch, runs the CLI, appends every line to `/logs/progress.log`, commits what the CLI left uncommitted, and always writes `/logs/report.json` and `REPORT.md`: outcome (`changes`, `no_changes`, `error`, `timeout`, `quota` with `resets_at`, `unreachable`, `handoff`), exit code, duration, commits, files with line counts, the CLI's summary, and its cost when it reports one. **test** and **login** print one `CITY-RESULT {json}` or `CITY-ERROR` line for the dispatcher. **version** prints the hash of the image's adapter code: the dispatcher gives no job to a worker whose image has other code than the city, and queues one forced `patch` task per image and code hash (saved in `city_state` so it never loops while a patch run is active or after a failure; failures appear on the Workers page).

Every adapter refuses to start when a key that would bill an API is set (`PAID_KEYS` in `city/adapters/cli_base.py`), and claude also refuses a repository whose `.claude` settings name a key or another provider. A quota stop is read from the CLI's own message only: a successful job that writes about limits is a success.

- **aider:** checks that the model is pulled on Ollama first, runs Aider with no repository map (short prompts for a small model), auto-commits, no shell commands, and gives Aider the tracked files the job's text names. With the city's shared dependencies mounted, Aider runs the project's build command after its edits.
- **codex:** writes the city's `config.toml` in the login volume on every start (`forced_login_method = "chatgpt"`, credentials in a file, no update check, no analytics, no saved transcripts), checks `codex login status` says "Logged in using ChatGPT" (an API-key login is refused), then runs `codex exec --ephemeral` with the job's prompt on stdin. Its last message becomes the report's summary.
- **antigravity, copilot, grok, kiro, claude:** the same shape: a sign-in kept in the worker's `/login` volume, a headless run that may use every tool (the container is the sandbox), the CLI's own usage command or message for the reset time. Each file's docstring says what its CLI prints; [ADDING-A-WORKER.md](ADDING-A-WORKER.md) says how to add one.

Codex sandbox (`[codex] sandbox` in the file): `container` (the default) runs Codex without its own sandbox, because that sandbox needs user namespaces that the city's hardened containers do not have; the job container is the sandbox. A job can then read the worker's ChatGPT login and reach the internet, so sign it in with an account made for the city, with no payment method. `codex` uses Codex's own `workspace-write` sandbox, for hosts that allow it.
