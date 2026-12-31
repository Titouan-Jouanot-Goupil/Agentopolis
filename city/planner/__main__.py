"""The planner container's entrypoint. Standard library only.

    python -m city.planner start     ttyd on a unix socket (the default command)
    python -m city.planner session   what runs in the tmux session: Claude Code, then a shell
    python -m city.planner health    the container's health check
    python -m city.planner idle M    exit 0 if the admin's session was quiet M minutes (city.planner.review)
    python -m city.planner review    an automatic review run, started by the dispatcher (city.planner.review)
    python -m city.planner issues    an automatic issue run, started by the dispatcher (city.planner.review)

ttyd listens on a unix socket in a volume shared only with the web container,
so nothing on a Docker network can reach the terminal. Each browser that opens
the Planner page runs `tmux new-session -A -s planner`: the first one starts the
session (and Claude Code), the next ones attach to it.

After a restart (a reboot, a new image), the first session reopens the last
conversation with `claude --continue`, so nothing needs /resume.

Never an API key: the container refuses to start, and the session refuses to
run Claude Code, while a variable or setting that would bill an API is present.
Claude Code's managed settings (/etc/claude-code) force the claude.ai login.

Full access to the city (0.9.7): the container mounts /srv/city/app, the
settings and worker files, and the city user's rootless Docker socket. At start,
git trusts /srv/city/app (it belongs to the city user on the VM) and the city's
push key (the city_push_key secret, empty for none) is copied to a 0600 file in
/tmp, for ssh's `github-city` alias (PLAN.md) and github.com, with GitHub's
host keys pinned. The repo's own skills (/srv/city/app/.claude/skills: how the
city's READMEs, settings, feature logs and the admin's rules are kept) are
copied into ~/.claude/skills at each start, without their test cases.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

PROJECTS = Path(os.environ.get("CITY_PROJECTS_DIR", "/srv/city/projects"))
APP = Path(os.environ.get("CITY_APP_DIR", "/srv/city/app"))
PUSH_KEY_SECRET = Path(os.environ.get("CITY_PUSH_KEY_FILE", "/run/secrets/city_push_key"))
# GitHub's published ed25519 host key (the same pin as city/projects/gittask.py).
GITHUB_HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
SOCKET = os.environ.get("CITY_PLANNER_SOCKET", "/run/planner/ttyd.sock")
USAGE_FILE = Path(os.environ.get("CITY_PLANNER_USAGE_FILE", "/run/planner/usage.json"))
SESSION = "planner"
HERE = Path(__file__).parent

# Variables that make Claude Code use API billing or another provider instead of
# the claude.ai subscription (code.claude.com/docs/en/authentication).
PAID_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_PROFILE",
            "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID", "CLAUDE_CODE_USE_BEDROCK",
            "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "AWS_BEARER_TOKEN_BEDROCK",
            "OPENAI_API_KEY", "CODEX_API_KEY")
PAID_SETTINGS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport")


def paid_problems(env: dict | None = None, home: Path | None = None) -> list[str]:
    env = os.environ if env is None else env
    home = Path(env.get("HOME", "/home/planner")) if home is None else home
    problems = [f"{k} is set" for k in PAID_ENV if env.get(k)]
    for path in (home / ".claude" / "settings.json", home / ".claude" / "settings.local.json",
                 PROJECTS / ".claude" / "settings.json", PROJECTS / ".claude" / "settings.local.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        problems += [f"{key} is set in {path}" for key in PAID_SETTINGS if data.get(key)]
        problems += [f"{k} is set in the env block of {path}" for k in PAID_ENV
                     if isinstance(data.get("env"), dict) and data["env"].get(k)]
    return problems


def write_projects_notes(projects: Path = PROJECTS) -> None:
    """/srv/city/projects/CLAUDE.md is the planner's and the admin's own notes:
    written once, never overwritten. The city's rules are in /etc/claude-code/CLAUDE.md."""
    notes = projects / "CLAUDE.md"
    if not notes.exists():
        notes.write_text((HERE / "projects-notes.md").read_text())


def setup_city_access(home: Path, secret: Path = PUSH_KEY_SECRET, tmp: Path = Path("/tmp"),
                      app: Path = APP) -> list[str]:
    """Git and ssh for changing the city. Returns what is missing, for the log."""
    missing = []
    if (app / ".git").exists():
        have = subprocess.run(["git", "config", "--global", "--get-all", "safe.directory"],
                              capture_output=True, text=True).stdout.split()
        if str(app) not in have:
            subprocess.run(["git", "config", "--global", "--add", "safe.directory", str(app)], check=False)
    else:
        missing.append(f"{app} is not mounted")
    ssh = home / ".ssh"
    ssh.mkdir(mode=0o700, exist_ok=True)
    key = tmp / "city-push-key"
    key.unlink(missing_ok=True)
    try:
        data = secret.read_text().strip() if secret.is_file() else ""
    except OSError:
        data = ""
    if data:
        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(data + "\n")
    else:
        missing.append("no push key (the city_push_key secret is empty): git push to GitHub will fail")
    (ssh / "known_hosts_city").write_text(f"github.com {GITHUB_HOST_KEY}\n")
    (ssh / "config").write_text(
        "# Written by the city at each start (city/planner/__main__.py): edits are lost.\n"
        "Host github-city github.com\n"
        "  HostName github.com\n"
        "  User git\n"
        f"  IdentityFile {key}\n"
        "  IdentitiesOnly yes\n"
        f"  UserKnownHostsFile {ssh / 'known_hosts_city'}\n"
        "  StrictHostKeyChecking yes\n")
    os.chmod(ssh / "config", 0o600)
    return missing


SYNC_MARK = ".from-city-repo"


def sync_city_skills(home: Path, app: Path = APP) -> list[str]:
    """Copy the repo's skills into ~/.claude/skills, replacing the copies made at an earlier
    start and removing those the repo no longer has. A skill the planner or the admin
    made by hand (no mark file) is never touched. Returns the names copied."""
    source, target = app / ".claude" / "skills", home / ".claude" / "skills"
    target.mkdir(parents=True, exist_ok=True)
    names = sorted(d.name for d in source.iterdir()
                   if d.is_dir() and not d.is_symlink() and (d / "SKILL.md").is_file()) if source.is_dir() else []
    for old in target.iterdir():
        if old.is_dir() and (old / SYNC_MARK).exists() and old.name not in names:
            shutil.rmtree(old)
    copied = []
    for name in names:
        dest = target / name
        if dest.exists() and not (dest / SYNC_MARK).exists():
            continue                      # a skill of the same name made by hand wins
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(source / name, dest, symlinks=False,
                        ignore=shutil.ignore_patterns("evals", "__pycache__", "*.pyc"))
        (dest / SYNC_MARK).write_text("Copied from /srv/city/app/.claude/skills at the planner's start: edits are lost.\n")
        copied.append(name)
    return copied


def has_conversation(home: Path, projects: Path = PROJECTS) -> bool:
    """Claude Code keeps each folder's conversations in ~/.claude/projects/<folder
    with every other character than letters and digits turned into '-'>/*.jsonl."""
    folder = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(projects))
    try:
        return any(folder.glob("*.jsonl"))
    except OSError:
        return False


def claude_command(home: Path, projects: Path = PROJECTS) -> list[str]:
    return ["claude", "--continue"] if has_conversation(home, projects) else ["claude"]


def tmux_command(projects: Path = PROJECTS) -> list[str]:
    return ["tmux", "new-session", "-A", "-s", SESSION, "-c", str(projects),
            sys.executable, "-m", "city.planner", "session"]


def ttyd_command(socket: str = SOCKET, projects: Path = PROJECTS) -> list[str]:
    return ["ttyd", "--writable", "--interface", socket, "--max-clients", "4", "--cwd", str(projects),
            "--client-option", "titleFixed=City planner", "--client-option", "disableLeaveAlert=true",
            "--client-option", "fontSize=14", *tmux_command(projects)]


def start() -> None:
    problems = paid_problems()
    if problems:
        sys.exit("planner: refusing to start, this could bill an API: " + "; ".join(problems))
    os.umask(0o007)                      # the socket: the planner and web users (group 0) only
    write_projects_notes()
    home = Path(os.environ.get("HOME", "/home/planner"))
    for note in setup_city_access(home):
        print(f"planner: {note}", flush=True)
    try:
        print(f"planner: skills from the city's repo: {', '.join(sync_city_skills(home)) or 'none'}", flush=True)
    except OSError as exc:
        print(f"planner: the city's skills were not copied: {exc}", flush=True)
    try:
        if stat.S_ISSOCK(os.lstat(SOCKET).st_mode):
            os.unlink(SOCKET)            # left by the previous run
    except FileNotFoundError:
        pass
    print(f"planner: ttyd on {SOCKET}; Claude Code starts when the Planner page opens", flush=True)
    # Keep ttyd's exit status visible to Docker while refreshing the numbers-only file.
    from city.planner.usage import update as update_usage
    transcripts = [home / ".claude" / "projects", home / "reviews"]      # the sessions, the automatic runs
    cmd = ttyd_command()

    def refresh_usage() -> None:
        try:
            update_usage(transcripts, USAGE_FILE)
        except OSError as exc:
            print(f"planner: could not update token estimate: {exc}", flush=True)

    def refresh_loop() -> None:
        while True:
            time.sleep(600)
            refresh_usage()

    refresh_usage()
    threading.Thread(target=refresh_loop, name="planner-usage", daemon=True).start()
    try:
        process = subprocess.Popen(cmd)
    except OSError as exc:
        sys.exit(f"planner: ttyd does not start: {exc}")

    def stop_ttyd(*_) -> None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGTERM, stop_ttyd)
    sys.exit(process.wait())


BANNER = """\
City planner: Claude Code in /srv/city/projects.
- Sign in with your Claude Pro account (claude.ai). Never an API key.
- Check with /status that the login method is your claude.ai subscription.
- Keep "extra usage" off in claude.ai Settings > Usage, so nothing is billed beyond Pro.
- Detach with Ctrl-b d or just close the page: the session keeps running.
"""


def session() -> None:
    problems = paid_problems()
    if problems:
        print("Claude Code will not start, this could bill an API:\n- " + "\n- ".join(problems), flush=True)
        print("Remove it, then type `exit` and reopen the Planner page.", flush=True)
    else:
        print(BANNER, flush=True)
        cmd = claude_command(Path(os.environ.get("HOME", "/home/planner")))
        if "--continue" in cmd:
            print("Continuing the last conversation: /clear starts a new one.\n", flush=True)
        try:
            started = time.monotonic()
            code = subprocess.call(cmd, cwd=str(PROJECTS))
            if code != 0 and "--continue" in cmd and time.monotonic() - started < 10:
                print("Could not continue the last conversation: starting a new one.", flush=True)
                subprocess.call(["claude"], cwd=str(PROJECTS))
        except OSError as exc:
            print(f"claude does not start: {exc}", flush=True)
        print("\nClaude Code exited. Type `claude` to start it again, or `exit` to end the session.", flush=True)
    os.chdir(PROJECTS)
    os.execvp("bash", ["bash", "-l"])


def health() -> int:
    try:
        return 0 if stat.S_ISSOCK(os.stat(SOCKET).st_mode) else 1
    except OSError:
        return 1


def main(argv: list[str]) -> int:
    mode = argv[0] if argv else "start"
    if mode == "start":
        start()
    elif mode == "session":
        session()
    elif mode == "health":
        return health()
    elif mode in ("idle", "review", "issues", "audit"):
        # Started by docker exec, which gives umask 0000: write like every city process.
        os.umask(0o007)
        from city.planner.review import audit, idle, issues, review
        return {"idle": idle, "review": review, "issues": issues, "audit": audit}[mode](argv[1:])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
