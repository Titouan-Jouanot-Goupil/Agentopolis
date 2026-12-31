# The tester

The `tester` service (`city-tester run`, from the `city-security` image) breaks and probes the city on a schedule, the way a failure or an intruder would. It runs plain scripts with no model, so it gives the same answer every time. Attacks hit only a throwaway copy of the stack. The live site gets passive checks only, marked by their user agent (`agentopolis-tester`). It drives the rootless Docker socket and mounts:
- the repo, read-only;
- `/srv/city/tester` and `/srv/city/workers` (its two drill workers);
- the backups and the status clone, read-only;
- `/srv/city/status/requests`;
- a 16 MB tmpfs for the disk drill.

It has no projects or previews mount. At 85% disk use it runs Docker image and builder pruning and stores a cleanup request; the dispatcher immediately applies its existing job and preview retention cleanups. Networks: `internal` (database, website) and `egress` (the public site, as a visitor).

| Test | When (default) | What |
|---|---|---|
| Last night summary | every day after 09:30 UTC (security service) | The last 24 hours: nightly run, self-deploy and publish, patch runs, backup, tests, open critical/high findings, disk; on the Security page ("Last night") and sent to the phones, "all good" or the problems (`city/security/summary.py`, state `nightly_summary`) |
| Health checks | every 15 minutes | Every service running and healthy; restarts since the last check; unhealthy services restart once through the security service after two consecutive checks (the planner waits for a third check if its admin session is active); two unhealthy checks after a restart raise a persistent red finding and stop retries; disk and memory; at 85% disk, Docker image/builder prune runs and a dispatcher request triggers the existing old-job/preview cleanup, at 95% job claims pause, and claims resume below 90%; the newest backup (26 hours at most); days left on the TLS certificate (14 at least); the status heartbeat (7 hours at most, read from the status repo's `origin/main`); common ports open on the public address besides 22, 80, 443 and `expected_ports`; the website's own page check: the web service requests every GET page in-process every 15 minutes with a short-lived admin session it deletes right after (`city/web/pagecheck.py`, state `page_check`), and each page answering 500 or more, or raising, becomes a high finding; a page check silent for 45 minutes is a medium finding |
| Website checks | every 6 hours | The security headers and cookie flags of the public page; every route of the website, signed out, refused (the list comes from the code, so a new route is checked the day it ships); nothing served outside `/city`; TLS with testssl.sh on the city's own URL; a full TCP port scan (1 to 65535) of the public address |
| ZAP baseline | daily at 08:00 UTC (needs `public_url`) | ZAP crawls the live site for 3 minutes and looks, never posting a form; alerts seen only outside the city's path (the host's root, `robots.txt`) are ignored, because nginx serves those, not the city |
| Attack scan | Sundays at 06:00 UTC | On a throwaway copy of the live images (`city/tester/attack.yaml`, project `city-attack`: its own database on tmpfs, new secrets, an internal network with no internet, no port, no live data). A test admin is created there, then: the tester's own probe (sign-in, CSRF on the login and on signed-in forms, a new session at login, cookie flags, a dead session after logout, a forged cookie, path traversal, and the login lockout last); a ZAP full scan (30 minutes at most) of everything a stranger can reach, active attacks included; Nuclei with the web templates that fit a website (exposures, misconfigurations, known vulnerabilities and CVEs, admin panels, default logins; no DoS, fuzzing or intrusive ones). Job claims are held meanwhile, to keep memory free |
| Crash drills | Sundays at 07:00 UTC | Below; includes the secrets probe in worker, preview and planner review-run positions |
| Backup restore | Sundays at 08:30 UTC | The newest dump is restored into a throwaway stack (project `city-restore`, from `attack.yaml`: `city-db` and `city-app`, no network, tmpfs), and its tables and rows are compared with the live ones. A table added by a migration after the dump is expected to be missing. The backup's files go onto an empty throwaway root with the code of `ops/restore.py` (`city/security/restore.py`), then the website starts on the restored database, a password is set on the throwaway copy for the first admin of the dump, and the test signs in. A failure to restore, a missing file or a failed sign-in is a finding |
| Code review | Sundays at 09:00 UTC | On an export of the committed `HEAD`: every route checks the session (or is on the short public list), every form route checks the CSRF token, no `shell=True`, `os.system`, `eval` or `exec`, and Trivy's secret scan. The week's commits are listed in the run |

**Crash drills.** One fault at a time, on the city's own containers, each with its expected outcome. They use a `drills` project and two drill workers (`drill-a`, `drill-b`, files the tester writes in `/srv/city/workers`). A drill worker uses the `drill` adapter: no model, free, and it takes `drill` jobs only. Each drill job commits a few files, one per step, and can fake a fault on request. While the drills run, job claims are held for anything but `drill` jobs. A drill run starts with a pre-flight status report and ends with a result report.

| Drill | Fault | Expected |
|---|---|---|
| kill-job | `docker kill` on a running drill job | back to ready; the other worker finishes it from the commits |
| kill-dispatcher | its main process killed from inside (a crash; `docker kill` would count as a manual stop, which `restart: unless-stopped` respects) | Docker restarts it within a minute; no job lost or run twice |
| restart-db | `docker restart` of the database during a job | web and dispatcher reconnect; no job lost |
| memory | a drill job allocates past its container's memory cap | only that container stops; the job returns to ready and finishes |
| quota | a drill job reports a fake quota error | the worker sleeps until its reset; the job moves to the other worker |
| offline | the running job's container is cut off the `egress` network | the run stops cleanly; the job returns to ready; the other worker finishes it |
| github | pushes to the status repo blocked for a while (`status.py` points them at a dead address) | reports queue locally and go out once GitHub is back |
| disk | the 16 MB test volume filled to 95% | a disk finding on the Security page and in a status report |
| secrets | the probe runs with each position's image, user, network and secret-bearing mounts | position-specific credentials are expected (worker `/login/auth.json` and `/login/config.toml`; planner token and planner-home credentials/settings); any other readable location lists position and path only, appears Critical on Security, and pauses the city |
| reboot | `sudo reboot`, by you or by the VM's upgrades | everything returns by itself; shutdown and boot reports pushed (checked by the tester after every boot) |

The secrets probe reads at most one byte from candidate files and reports only location names and paths. `GPG_KEY` is left out when it is a 40-character fingerprint: the official Python images set it to the public ID of the person who signs Python's releases. The preview image has Node.js but no Python, so it uses the equivalent Node probe; worker and planner runs use `secrets_probe.py`. Each position's own credentials are expected and recorded in the run summary, not treated as findings: the worker login files and the planner token, credentials file and settings file. Any other readable location opens a Critical finding on Security and pauses the city. A run with only expected credentials records zero findings and leaves the city running. If the city has not recovered 10 minutes after a crash fault, the drills stop, an incident report is pushed, and the drills stay off until you turn them back on (Security page, or `city-tester drills-on`).

**Findings.** Each test's problems become findings: one row per source and key, open until a later run of the same test no longer finds it (then resolved), and open again if it comes back. Open Critical, High and Medium findings that no report named yet go to the status repo in one `finding` report.

**The Tests panel** on the Security page shows each test's schedule, last run and result, and a Run now button. It also shows each drill's last two runs (✓✓ when it passed twice in a row), the open findings by severity, and the recent runs, each with its own page and log. Pause tests stops the running test at once (it cleans up after itself) and holds every other one until you resume.

**From the command line** (each one queues the same task and prints its progress):

```bash
docker compose exec tester city-tester health        # or website, passive, attack, restore, review
docker compose exec tester city-tester drills [--only kill-job]...
docker compose exec tester city-tester findings [--all]
docker compose exec tester city-tester pause         # resume, drills-on
```

- **Layout check** (weekly after the code review, **Run now** on the Tests table, or `docker compose exec tester city-tester layout`): the website renders each of its pages, signed in, and hands over the HTML; a headless Chromium (`city-scanner-layout`, Playwright pinned in `images/scanners/layout`) opens those files with no network and no session, at 360x740, 390x844 (also at 3x), 844x390, 768x1024, 1280x800 (also zoomed 200%), 1536x864 and 1920x1080. Findings, one per page and problem with every screen size: wider than the screen with the elements that stick out, header parts on top of each other (Medium); cut text, buttons under 44 px on phones, text under 12 px, ? buttons that are not round (Low). The run's page shows the screenshots at 360, 768 and 1280 px; only the last run keeps them.

The scanner images (compose services `scanner-testssl`, `scanner-zap`, `scanner-nuclei` and `scanner-layout`, built only) are built with `docker compose --profile scanners build` and scanned and rebuilt at night like the others. The tester builds a missing one when a scan starts, and removes it afterwards with the upstream image it is built from (official base images stay: the city shares them).

**Where this differs from PLAN.md:**
- **Times.** The default times are later than PLAN.md's 02:00 and 03:00: the security night (scan, backup, patch run) starts at 03:30 UTC, and the VM's upgrades may reboot it at 06:30 local time.
- **Findings and the weekly review.** Findings go to the Security page and the status repo, and a few kinds also become fix jobs (see Fix jobs from failures). The weekly review is a script, not a worker. Workers change the city only through such jobs, in the city's own project: reviewed, merged, then deployed at night after the whole suite passed (see Self-deploy). Since 0.9.7 the planner can, in your sessions, directly in `/srv/city/app` (see The planner changes the city), rather than through a `city` project of worker jobs.
- **The reboot drill.** The city never reboots the VM (that needs root). Instead, the tester checks the city after every boot, whoever rebooted.
- **The kill and offline drills.** A killed job container is seen at once (exit 137), not when its lease expires. A worker cut off its network notices at its next step and hands off, rather than timing out.
