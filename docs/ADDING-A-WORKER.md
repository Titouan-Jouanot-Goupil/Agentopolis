# Adding or updating a worker

The checklist the city followed for Antigravity (0.9.41), Copilot (0.9.43), Kiro (0.9.61)
and Grok (0.9.63). Follow it for every new kind of worker, and the update part for every
version bump of a worker's CLI.

## 1. Research (no code)

- **Free plan**: a $0 plan with no card, and what it allows (agent use from the CLI?).
- **Terms**: unattended / scripted use allowed? Quote the sentence and keep the link
  (docs/WORKER-TERMS.md). One account per provider; never several free accounts.
- **Non-interactive mode**: a one-shot prompt that edits files in the current folder
  and exits (`-p`, `exec`, `--no-interactive`...), and the flag that auto-approves tools
  (the job container is the sandbox).
- **Login without a keyring**: a device code or a pasted code, and a plain-file token
  that can live in a mounted volume (where exactly?).
- **Quota contract**: the exact error when the allowance runs out, and a command that
  shows what is left and when it resets (`usage`, `/usage`...).
- **Install**: a pinned release with a checksum the vendor publishes (GitHub release
  digest, a .sha256 next to the file, a manifest or an npm lockfile), at least 7 days old.
- **Paid paths to refuse**: API key variables, cloud credentials (AWS, Bedrock...),
  custom provider settings.

## 2. Spike in a throwaway container

Use a folder under /srv/city/projects/agentopolis-main/<name>-spike (Docker cannot see
/tmp). In the city-app image as uid 10001: download and verify, `--version`, `--help`,
the login (the admin approves), where the token lands, a headless prompt that writes a
file, the usage command. Then run the adapter's test mode in the built image with
`--read-only` and `--tmpfs /tmp:rw,noexec,nosuid`, like a job. Delete the spike folder
afterwards: it holds a copy of the admin's login.

## 3. Code (one commit)

- `city/adapters/<name>.py`: `run`, `handoff`, `test`, `login`, on top of `city/adapters/cli_base.py`,
  which holds what every signed-in CLI shares: `clean_env` (drops the paid variables), `home`
  (`$CITY_LOGIN_DIR`), `model_args`, `prompt_args`, `ask` and `ask_usage` (short questions to the
  CLI), `json_result`, `report_fields`, `with_usage` (reset time), `shell_test` (the whole test task)
  and the sign-in helpers. Write only what this CLI does differently: its command line, its login
  check, its quota words, how to read its answer and its tokens. Turn off self-update and telemetry.
- `city/adapters/cli_base.py`: its line in `PAID_KEYS` (the variables that could bill: refused at the
  start, never passed on). `city/adapters/__main__.py`: `adapters()`.
- `city/workers/files.py`: `ADAPTERS`, `ADAPTER_SPECS` (image, network egress, login True)
  and the network check.
- Sign-in box: a regex in `city/web/routes/workers.py` (`signin_prompt`) and the wording in
  `partials/worker_task.html`, unless an existing kind (device code, pasted code, link) fits.
- `city/workers/login_steps.py`: the "How to log in again" steps (a test fails without them).
- `images/worker-<name>/`: a fetch script that checks the checksum, the Dockerfile (python
  `-P` entrypoint, uid 10001, `/login` volume, Node.js like the others).
- `compose.yaml` (profile workers), `city/security/images.py` `TOOL_CHECKS`,
  `city/security/releases.py` `SOURCES` (GitHub, npm or PyPI sources only),
  `tests/test_phase7.py` (image catalog list and its fake compose config).
- `ops/workers/<name>-free.toml` (disabled), `city/workers/proposals.toml` (a test fails
  without a proposal), `tests/test_adapter_<name>.py` (fake CLI: job, login check, quota,
  refused keys, sign-in box, example file; skip the example when ops/ is absent).
- Docs: README.md (workers row), CHANGELOG.md (its row), docs/WORKERS.md, README-LARGE.md (stack table, layout, build
  command, "Log in (<name>)" bullet, adapter list, tests list), CONTRIBUTING.md (image
  lists), docs/WORKER-TERMS.md, docs/WORKER-OPTIONS.md.
- Bump the version once, run the full suite.

## 4. Deploy and sign in

1. `docker builder prune -af` if the disk is above 80% (the patch run also caps it).
2. A change to `city/adapters/` changes the adapter code hash: rebuild ALL worker images
   (`docker compose --profile workers build`), or workers refuse jobs.
3. Deploy city-app (the patch run tests it on a throwaway stack).
4. Copy the example to `/srv/city/workers/<name>.toml` (disabled) with a rank: small free
   allowances get a low rank and capability `cheap`.
5. The admin presses Log in, Test, Enable on the worker's page.
6. Open the pull request (or let the self-publish flow do it).

## Updating a worker's CLI version

- The pin and checksum live in `images/worker-<name>/Dockerfile` (`ARG <NAME>_VERSION`,
  `ARG <NAME>_SHA256_AMD64`), or in `package.json` + `package-lock.json` for Copilot.
- Take a release at least 7 days old; take the checksum from the vendor, never from your
  own download only.
- Re-check: `--help` for renamed flags, the login file location, the usage command's
  output (the adapter parses it), the quota error text. Run the image's test mode.
- Rebuild that image, run its Test on the Workers page.
