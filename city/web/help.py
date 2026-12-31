"""The "?" help next to page and section titles (issue #17).

Each entry is a short explanation of what a page or a section shows and how
that part of the city works, in plain text: templates escape it. The macro in
templates/partials/help.html renders it as a popover, with no script. Keep each
text true to the code and to README-LARGE.md, which has the details.
"""

HELP: dict[str, tuple[str, str]] = {
    "city": (
        "The City page",
        "The whole city, refreshed every 2 seconds. The planner sits in the centre and each worker "
        "around it; a thick spoke with arrows means that worker's job moved data in the last 10 seconds. "
        "Worker cards: green while working or idle, amber while sleeping until a quota resets or waiting "
        "for memory, red on an error, grey when disabled or locked. Service cards open the service's log "
        "and its Restart button. Pause the city stops new jobs and preview builds; running jobs finish.",
    ),
    "news": (
        "What's new",
        "Each version of the city and what it changed, newest first. Open an entry for the details. "
        "The dot in the menu means a version came out since you last opened this page in this browser.",
    ),
    "projects": (
        "Projects",
        "A project is one git repository the city works on, kept in /srv/city/projects/<name>. "
        "Clone one from a host allowed in git_hosts, or start an empty one. Every project starts paused: "
        "press Start on its page when jobs may run. A clone the planner asks for waits here until you "
        "approve it.",
    ),
    "project": (
        "A project",
        "Its jobs as a graph and a table, its preview settings and a form for a new job. Start lets the "
        "dispatcher claim its jobs; Pause stops new claims, and running jobs finish. The planner merges "
        "accepted jobs into the project's main clone. When pull requests are turned on, the city pushes "
        "the branch with the project's credential and opens the pull request.",
    ),
    "task-graph": (
        "Task graph",
        "Each job sits right of the jobs it waits for, coloured by its status. A job starts only once "
        "every job it depends on is accepted. Dashed lines lead from a split job to the smaller jobs that "
        "replaced it. Click a node to open the job.",
    ),
    "preview-settings": (
        "Preview settings",
        "The commands that install and build the site, and the folder the build writes. With them the "
        "city installs the dependencies once per lockfile, builds every job that reaches review with "
        "commits (the build check), and builds previews you open from a job's page. The build gets the "
        "path the site is served under in $CITY_PREVIEW_BASE.",
    ),
    "jobs": (
        "Jobs",
        "A job is one task for one worker. ready: waiting for a worker. claimed: a container runs it. "
        "in review: a report is in. Then accepted, retry (sent back with feedback), split (replaced by "
        "smaller jobs), failed (no report) or cancelled. waiting input: it holds questions for you. "
        "A job starts once the jobs it depends on are accepted. Jobs are never deleted. "
        "The search box matches a title or an exact job number; the project menu narrows the list; "
        "both combine with the status tabs.",
    ),
    "job": (
        "A job",
        "Its goal and done criteria, its status and worker, the live log while it runs, then the report, "
        "the diff and the build check. Accept: it met its done criteria, and the jobs that wait for it can "
        "start. Retry: it goes back with your feedback. Cancel: it is dropped, with its history kept. "
        "Merging an accepted branch is the planner's step.",
    ),
    "questions": (
        "Questions for you",
        "The planner asked these instead of guessing: workers must never invent facts about you or your "
        "work. Answer every question; \"I don't know\" is an answer. Your answers become this job's "
        "report, and every job that depends on it gets them in its prompt.",
    ),
    "workers": (
        "Workers",
        "A worker is a coding tool (Aider or Codex) with its model and its login, defined by one TOML "
        "file. The dispatcher gives each free worker a job that matches its capabilities. A worker that "
        "hits its quota sleeps until the reset, and its job goes to another worker with its commits. "
        "Free and Included workers run; a Paid worker stays locked unless the three locks on Settings "
        "are open.",
    ),
    "planner": (
        "The planner",
        "Claude Code on your Claude Pro subscription, in a session that keeps running when you close this "
        "page. It turns your goals into small jobs, reviews their reports, accepts or retries them, and "
        "merges the accepted ones. It never uses an API key, and every message uses your Pro limits.",
    ),
    "auto-reviews": (
        "Automatic reviews",
        "When jobs reach review, the city starts a run of the planner by itself, once your own session "
        "has been quiet for a while. The run reviews, merges, retries and files fix jobs, but cannot ask "
        "you anything: what needs you goes under \"For the admin\" in /srv/city/projects/CLAUDE.md. "
        "It has the projects only: no Docker, no city code, no push key. With issues_repo set, new or edited "
        "GitHub issues opened by the repo's owner start the same kind of run, which files their jobs.",
    ),
    "security": (
        "Security",
        "The security service keeps the VM and the city's images patched. Every night it scans them with "
        "Trivy, backs up the database, checks for new releases of the pinned tools, and rebuilds the "
        "images that need it. A patch run tests each new image on a throwaway stack first, replaces the "
        "services one at a time, and puts the previous image back on any failure.",
    ),
    "status": (
        "Status",
        "The VM's CPU, memory and disk, sampled every minute by the dispatcher; the disk the city itself "
        "uses (every 10 minutes); each running container; and the version of the website and of the "
        "dispatcher. The page refreshes every 30 seconds.",
    ),
    "settings": (
        "Settings",
        "What the website can change: the Paid lock confirmation and the git credentials. Everything "
        "else lives in /srv/city/settings.toml, shown at the bottom. The website cannot write that file: "
        "edit it on the VM, then restart the services that read it.",
    ),
    "for-admins": (
        "For admins",
        "This page shows the planner's notes that need your attention. The planner and its automatic runs write "
        "them under the 'For the admin' heading in /srv/city/projects/CLAUDE.md. The dispatcher copies the section "
        "to the database, and this page refreshes from that copy within a minute.",
    ),
    "paid": (
        "Paid workers",
        "A Paid worker runs only when all three locks are open: allow_paid_workers = true in "
        "settings.toml with PAID typed here, i_accept_charges = true in the worker's file, and a "
        "monthly_cap_eur in that file. A worker file with no cost class counts as Paid. A quota error "
        "never switches a worker to a paid path.",
    ),
    "git-credentials": (
        "Git credentials",
        "For private repositories, and for pull requests. A deploy key is made here: add its public half "
        "to the repository. A token or a private key is never shown again. Only the git containers that "
        "need a credential get it; workers never do. Pull requests need a credential with write access.",
    ),
}
