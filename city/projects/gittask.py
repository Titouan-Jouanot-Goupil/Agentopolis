"""Git work, run inside a short-lived container started by the dispatcher.

    python -m city.projects.gittask      (the task is in $CITY_TASK, as JSON)

The container mounts at most one project folder, runs as a non-root user with
no capabilities, and has network access only for check, clone and fetch. Hooks
are off in every repository. Progress goes to stderr; the last stdout line is
"CITY-RESULT <json>" on success or "CITY-ERROR <message>" on failure.

A private repository's credential is mounted read-only at $CITY_GIT_CREDENTIAL (see
city/projects/credentials.py). A token reaches git through a credential helper (this
module, "credential get"), for its own host only; a deploy key is copied to a private
file in /tmp. The SSH host keys of github.com and gitlab.com are pinned.

Operations:
  check    git ls-remote: the branches and the default branch of a URL
  clone    clone a URL into <project>/repo
  init     start an empty repository in <project>/repo
  prepare  fetch, then make the job's workspace <project>/work/<id> on its own branch, from
           repo's default branch (the planner's merges), with its dependencies merged in
  collect  bring the job's branch back into <project>/repo, measure it, and return its diff
  export   a fresh copy of a job's branch (no .git) in <project>/preview/<id>/src, for a preview build
  pushcheck  a dry-run push to agentopolis/credential-check: can the credential write? Writes nothing
  push     push a branch of <project>/repo to a branch of the remote and open a pull request (merge
           request), from a bare copy in /tmp: the repository's own config, which the planner can
           write, is never used while the credential is mounted
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from city.projects.urls import UrlError, parse_git_url

PROJECTS_ROOT = os.environ.get("CITY_PROJECTS_DIR", "/srv/city/projects")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
IDENTITY = ["-c", "user.name=Agentopolis", "-c", "user.email=city@example.invalid"]
NO_HOOKS = ["-c", "core.hooksPath=/dev/null"]
MAX_FILES = 300
MAX_DIFF = 400_000           # characters of a job's diff kept for its page


# Published ed25519 host keys (checked against the fingerprints GitHub and GitLab publish).
# Other allowed hosts are trusted on first use, within one container.
KNOWN_HOSTS = {
    "github.com": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl",
    "gitlab.com": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAfuCHKVTjquxvt6CM6tdG4SLp1Btn/nOeHHE5UOzRdf",
}
TMP = Path(os.environ.get("CITY_GIT_TMP", "/tmp"))
CREDENTIAL_ENV = "CITY_GIT_CREDENTIAL"


class TaskError(Exception):
    pass


def load_credential() -> dict | None:
    path = os.environ.get(CREDENTIAL_ENV)
    if not path:
        return None
    from city.projects.credentials import CredentialError, load
    try:
        return load(path)
    except (CredentialError, OSError) as exc:
        raise TaskError(f"the git credential cannot be read: {exc}") from None


def ssh_command() -> str:
    """ssh for git: pinned host keys, and the deploy key when there is one."""
    known = TMP / "city-known-hosts"
    if not known.exists():
        known.write_text("".join(f"{h} {k}\n" for h, k in KNOWN_HOSTS.items()))
    cmd = (f"ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile={known}"
           " -o ConnectTimeout=20")
    cred = load_credential()
    if cred and cred["kind"] == "ssh":
        key = TMP / "city-git-key"
        if not key.exists():
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(str(cred.get("private_key", "")).rstrip("\n") + "\n")
        cmd += f" -i {key} -o IdentitiesOnly=yes -o IdentityAgent=none"
    return cmd


def git_env(network: bool) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
                           " -o UserKnownHostsFile=/tmp/known_hosts -o ConnectTimeout=20",
        "GIT_ALLOW_PROTOCOL": "https:ssh" if network else "file",
    }
    if network:
        env["GIT_SSH_COMMAND"] = ssh_command()
        cred = load_credential()
        if cred and cred["kind"] == "token":
            # Only this helper answers, and only for the token's own host.
            env.update({CREDENTIAL_ENV: os.environ[CREDENTIAL_ENV], "GIT_CONFIG_COUNT": "2",
                        "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
                        "GIT_CONFIG_KEY_1": "credential.helper",
                        "GIT_CONFIG_VALUE_1": f"!{sys.executable} -m city.projects.gittask credential"})
            if os.environ.get("PYTHONPATH"):
                env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    return env


def credential_helper(action: str, stdin=None) -> int:
    """git's credential helper protocol: answer "get" for the token's host over HTTPS."""
    if action != "get":
        return 0                          # store and erase: nothing is ever written
    fields = {}
    for line in (stdin or sys.stdin).read(10_000).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key] = value
    try:
        cred = load_credential()
    except TaskError:
        return 0
    if (cred and cred["kind"] == "token" and fields.get("protocol") == "https"
            and fields.get("host", "").lower() == str(cred.get("host", "")).lower()):
        sys.stdout.write(f"username={cred['username']}\npassword={cred['token']}\n")
    return 0


def git(*args: str, cwd: str | None = None, network: bool = False, timeout: int = 600,
        progress: bool = False) -> str:
    cmd = ["git", *NO_HOOKS, *args]
    try:
        p = subprocess.run(cmd, cwd=cwd, env=git_env(network), timeout=timeout, text=True,
                           stdout=subprocess.PIPE, stderr=None if progress else subprocess.PIPE)
    except subprocess.TimeoutExpired:
        raise TaskError(f"git {args[0]} timed out after {timeout} s") from None
    if p.returncode != 0:
        detail = (p.stderr or "").strip().splitlines()[-3:] if not progress else []
        raise TaskError(f"git {args[0]} failed" + (": " + " / ".join(detail) if detail else ""))
    return p.stdout


def git_text(*args: str, cwd: str, timeout: int = 300) -> str:
    """Output that may not be UTF-8 (a diff): undecodable bytes are replaced."""
    try:
        p = subprocess.run(["git", *NO_HOOKS, *args], cwd=cwd, env=git_env(False), timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        raise TaskError(f"git {args[0]} timed out after {timeout} s") from None
    if p.returncode != 0:
        raise TaskError(f"git {args[0]} failed: " + p.stderr.decode(errors="replace").strip()[-300:])
    return p.stdout.decode(errors="replace")


def suggest_preview(repo: Path) -> dict:
    """Install, build and output settings for previews, guessed from the files.
    Only a proposal: an admin confirms them on the project's page."""
    pkg = repo / "package.json"
    if pkg.is_file() and not pkg.is_symlink():
        try:
            data = json.loads(pkg.read_text(errors="replace")[:500_000])
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
        deps = {}
        for key in ("dependencies", "devDependencies"):
            if isinstance(data.get(key), dict):
                deps.update(data[key])
        if (repo / "pnpm-lock.yaml").exists():
            install = "corepack pnpm install --frozen-lockfile"
        elif (repo / "yarn.lock").exists():
            install = "corepack yarn install --frozen-lockfile"
        elif (repo / "package-lock.json").exists():
            install = "npm ci"
        else:
            install = "npm install"
        frameworks = [("astro", "Astro", "dist"), ("next", "Next.js (static export)", "out"),
                      ("nuxt", "Nuxt", ".output/public"), ("@sveltejs/kit", "SvelteKit", "build"),
                      ("gatsby", "Gatsby", "public"), ("@11ty/eleventy", "Eleventy", "_site"),
                      ("@docusaurus/core", "Docusaurus", "build"), ("react-scripts", "Create React App", "build"),
                      ("vite", "Vite", "dist")]
        name, output = "Node.js", "dist"
        for dep, label, out in frameworks:
            if dep in deps:
                name, output = label, out
                break
        build = "npm run build" if "build" in scripts else ""
        if build and re.search(r"\b(astro|vite) build\s*$", str(scripts.get("build") or "")):
            build += ' -- --base "$CITY_PREVIEW_BASE"'        # served under /city/preview/<job>/, no config change
        return {"framework": name, "install_cmd": install, "build_cmd": build, "output_dir": output}
    if any((repo / f).is_file() for f in ("hugo.toml", "hugo.yaml")):
        return {"framework": "Hugo (needs a preview image with hugo)", "install_cmd": "", "build_cmd": "hugo",
                "output_dir": "public"}
    if (repo / "index.html").is_file():
        return {"framework": "static files", "install_cmd": "", "build_cmd": "", "output_dir": "."}
    return {}


def project_dir(spec: dict) -> Path:
    raw = spec.get("project_dir", "")
    root = Path(PROJECTS_ROOT).resolve()
    d = Path(raw).resolve()
    if d.parent != root or not re.match(r"^[a-z0-9][a-z0-9-]{0,39}$", d.name):
        raise TaskError("project folder outside the projects root")
    return d


def checked_url(spec: dict) -> str:
    try:
        return parse_git_url(spec.get("url", ""), spec.get("allowed_hosts", [])).url
    except UrlError as exc:
        raise TaskError(str(exc)) from None


def rev(ref: str, cwd: str) -> str | None:
    """The commit a ref points to, or None."""
    try:
        return git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=cwd).strip() or None
    except TaskError:
        return None


def is_ancestor(a: str, b: str, cwd: str) -> bool:
    try:
        git("merge-base", "--is-ancestor", a, b, cwd=cwd)
        return True
    except TaskError:
        return False


def checked_branch(name: str) -> str:
    if not name or not BRANCH_RE.match(name) or ".." in name or name.startswith(("-", "/")) or name.endswith("/"):
        raise TaskError(f"invalid branch name: {name!r}")
    return name


# ---------- operations ----------

def op_check(spec: dict) -> dict:
    url = checked_url(spec)
    out = git("ls-remote", "--symref", "--", url, network=True, timeout=90)
    branches, default = [], None
    for line in out.splitlines():
        if line.startswith("ref: ") and line.endswith("\tHEAD"):
            ref = line[5:].split("\t")[0]
            if ref.startswith("refs/heads/"):
                default = ref[len("refs/heads/"):]
        else:
            parts = line.split("\t")
            if len(parts) == 2 and parts[1].startswith("refs/heads/"):
                branches.append(parts[1][len("refs/heads/"):])
    return {"branches": branches[:200], "branch_count": len(branches), "default_branch": default}


def op_clone(spec: dict) -> dict:
    url = checked_url(spec)
    d = project_dir(spec)
    repo, partial = d / "repo", d / "repo.partial"
    if repo.exists():
        raise TaskError("this project already has a repository")
    d.mkdir(exist_ok=True)
    for sub in ("work", "logs"):
        (d / sub).mkdir(exist_ok=True)
    if partial.exists():
        shutil.rmtree(partial)
    args = ["clone", "--progress", "--no-recurse-submodules", "--config", "core.hooksPath=/dev/null"]
    if spec.get("branch"):
        args += ["--branch", checked_branch(spec["branch"])]
    git(*args, "--", url, str(partial), network=True, timeout=1800, progress=True)
    partial.rename(repo)
    branch = git("symbolic-ref", "--short", "HEAD", cwd=str(repo)).strip()
    head = git("rev-parse", "HEAD", cwd=str(repo)).strip()
    return {"default_branch": branch, "head": head, "preview": suggest_preview(repo)}


def op_init(spec: dict) -> dict:
    d = project_dir(spec)
    repo = d / "repo"
    if repo.exists():
        raise TaskError("this project already has a repository")
    branch = checked_branch(spec.get("branch") or "main")
    d.mkdir(exist_ok=True)
    for sub in ("work", "logs"):
        (d / sub).mkdir(exist_ok=True)
    git("init", "--quiet", "-b", branch, str(repo))
    git("config", "core.hooksPath", "/dev/null", cwd=str(repo))
    git(*IDENTITY, "commit", "--quiet", "--allow-empty", "-m", "Start", cwd=str(repo))
    head = git("rev-parse", "HEAD", cwd=str(repo)).strip()
    return {"default_branch": branch, "head": head}


def op_prepare(spec: dict) -> dict:
    d = project_dir(spec)
    repo = d / "repo"
    job_id = int(spec["job_id"])
    branch = checked_branch(spec["branch"])
    default = checked_branch(spec.get("default_branch") or "main")
    work = d / "work" / str(job_id)
    for sub in ("work", "logs"):
        (d / sub).mkdir(exist_ok=True)
    (d / "logs" / str(job_id)).mkdir(exist_ok=True)

    remotes = git("remote", cwd=str(repo)).split()
    if work.exists() and any(work.iterdir()):
        # A later attempt continues in the same workspace, with its commits and handoff.
        exclude_node_modules(work)
        return {"created": False, "fetched": False, "workdir": str(work), "base_commit": None}
    fetched, fetch_error = False, None
    if "origin" in remotes and spec.get("fetch", True):
        try:
            git("fetch", "--quiet", "--prune", "--no-tags", "origin", cwd=str(repo), network=True, timeout=600)
            fetched = True
        except TaskError as exc:       # the remote is down: the job starts from what the city has
            fetch_error = str(exc)[:500]
    # The planner merges accepted jobs into repo's own default branch, which may
    # never be pushed: a new job starts from it, so it sees that work. Only when
    # the remote moved ahead and the local branch has nothing of its own does the
    # job start from the remote's latest commit instead.
    local = rev(f"refs/heads/{default}", str(repo))
    remote = rev(f"refs/remotes/origin/{default}", str(repo)) if "origin" in remotes else None
    if local and remote and local != remote and is_ancestor(local, remote, str(repo)):
        base = remote
    else:
        base = local or remote or git("rev-parse", "--verify", "HEAD^{commit}", cwd=str(repo)).strip()

    if work.exists():
        work.rmdir()
    # A full copy (no hardlinks): a job can never alter the main repository's objects.
    git("clone", "--quiet", "--no-hardlinks", "--no-checkout", "--", str(repo), str(work), timeout=600)
    # A job that ran before and lost its workspace (closed, then tried again) goes on
    # from its own commits, which were brought back to the repository.
    own = rev(f"refs/remotes/origin/{branch}", str(work))
    known = str(spec.get("base_commit") or "")
    resumed = bool(own and re.fullmatch(r"[0-9a-f]{40,64}", known) and rev(known, str(work))
                   and is_ancestor(known, own, str(work)))
    if resumed:
        base = known
    git(*IDENTITY, "checkout", "--quiet", "--no-track", "-b", branch, own if resumed else base, cwd=str(work))
    # Jobs this one depends on are accepted, but the planner may not have merged
    # them yet: bring in each branch the base lacks, so the job sees their work.
    merged = []
    for dep in [] if resumed else [checked_branch(b) for b in spec.get("dependencies") or []]:
        ref = f"refs/remotes/origin/{dep}"
        if rev(ref, str(work)) is None or is_ancestor(ref, "HEAD", str(work)):
            continue                                   # no branch (no changes), or already in the base
        try:
            git(*IDENTITY, "merge", "--quiet", "--no-ff", "--no-edit", "-m",
                f"Merge {dep}, a job this one depends on", ref, cwd=str(work))
        except TaskError as exc:
            shutil.rmtree(work, ignore_errors=True)    # a retry prepares a fresh workspace
            raise TaskError(f"{dep}, a job this one depends on, conflicts with the default branch or another"
                            f" dependency: merge them in repo/ by hand, then retry this job ({exc})") from None
        merged.append(dep)
    if merged:
        base = git("rev-parse", "--verify", "HEAD^{commit}", cwd=str(work)).strip()   # the job's own changes start here
    git("remote", "remove", "origin", cwd=str(work))
    git("config", "core.hooksPath", "/dev/null", cwd=str(work))
    exclude_node_modules(work)
    return {"created": True, "fetched": fetched, "fetch_error": fetch_error, "workdir": str(work),
            "base_commit": base, "dependencies_merged": merged, "resumed": resumed}


def save_branch(repo: Path, work: Path, branch: str) -> None:
    """Make sure the commits of a workspace's branch are in the repository; TaskError when they
    are not and cannot be. Never moves a branch backwards, never brings back a merged one."""
    out = git("ls-remote", "--", str(work), f"refs/heads/{branch}", cwd=str(repo)).split()
    if not out or rev(out[0], str(repo)):
        return
    git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--", str(work),
        f"refs/heads/{branch}:refs/heads/{branch}", cwd=str(repo), timeout=300)


def op_release(spec: dict) -> dict:
    """Remove the workspaces of closed jobs, each one only once its commits are in the repository."""
    d = project_dir(spec)
    removed, kept = [], {}
    for item in spec.get("jobs") or []:
        job_id = int(item["id"])
        work = d / "work" / str(job_id)
        if work.is_symlink() or not work.is_dir():
            continue
        try:
            if item.get("branch") and (work / ".git").is_dir():
                save_branch(d / "repo", work, checked_branch(item["branch"]))
            shutil.rmtree(work)
            removed.append(job_id)
        except (TaskError, OSError) as exc:
            kept[str(job_id)] = str(exc)[:300]
    return {"removed": removed, "kept": kept}


def op_forget(spec: dict) -> dict:
    """Delete the branches of deleted jobs that are merged into the default branch."""
    repo = project_dir(spec) / "repo"
    default = checked_branch(spec.get("default_branch") or "main")
    removed = []
    for job_id in spec.get("jobs") or []:
        for branch in git("for-each-ref", "--format=%(refname:short)", f"refs/heads/job/{int(job_id)}-*",
                          cwd=str(repo)).split():
            if is_ancestor(f"refs/heads/{branch}", f"refs/heads/{default}", str(repo)):
                git("branch", "--quiet", "-D", "--", branch, cwd=str(repo))
                removed.append(branch)
    return {"removed": removed}


def exclude_node_modules(work: Path) -> None:
    """The city mounts the shared node_modules into the workspace: never commit it,
    even in a repository whose .gitignore forgets it (.git/info/exclude is local)."""
    info = work / ".git" / "info"
    if not (work / ".git").is_dir() or (work / ".git").is_symlink():
        return
    info.mkdir(exist_ok=True)
    exclude = info / "exclude"
    if exclude.is_symlink():
        return
    text = exclude.read_text(errors="replace") if exclude.exists() else ""
    if "/node_modules/" not in text.splitlines():
        exclude.write_text(text + ("" if not text or text.endswith("\n") else "\n")
                           + "# the city's shared, read-only install\n/node_modules/\n")


def op_collect(spec: dict) -> dict:
    """Fetch the job's branch from its workspace into the main repository, then
    measure it there. Fetching from an untrusted repository is safe: git runs
    upload-pack in it, which ignores the repository's hooks and risky settings."""
    d = project_dir(spec)
    repo, work = d / "repo", d / "work" / str(int(spec["job_id"]))
    branch = checked_branch(spec["branch"])
    base = spec.get("base_commit") or ""
    if not re.fullmatch(r"[0-9a-f]{40,64}", base):
        raise TaskError("missing base commit")
    if not (work / ".git").exists():
        return {"branch_found": False, "commits": 0, "files": []}
    try:
        git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--", str(work),
            f"+refs/heads/{branch}:refs/heads/{branch}", cwd=str(repo), timeout=300)
    except TaskError as exc:
        return {"branch_found": False, "commits": 0, "files": [], "error": str(exc)}
    head = git("rev-parse", f"refs/heads/{branch}", cwd=str(repo)).strip()
    commits = int(git("rev-list", "--count", f"{base}..{head}", cwd=str(repo)).strip() or 0)
    files, ins, dels = [], 0, 0
    raw = git("diff", "--numstat", "-z", "--no-renames", base, head, cwd=str(repo))
    for entry in raw.split("\0"):
        parts = entry.split("\t", 2)
        if len(parts) != 3:
            continue
        a, r, path = parts
        added = int(a) if a.isdigit() else None
        removed = int(r) if r.isdigit() else None
        ins += added or 0
        dels += removed or 0
        if len(files) < MAX_FILES:
            files.append({"path": path[:300], "added": added, "deleted": removed})
    # The diff for the job's page: never through an external diff tool or a
    # textconv filter the repository could name.
    diff = git_text("diff", "--no-ext-diff", "--no-textconv", "--no-color", base, head, cwd=str(repo))
    return {"branch_found": True, "head": head, "commits": commits, "files": files,
            "file_count": len([e for e in raw.split("\0") if e.count("\t") >= 2]),
            "insertions": ins, "deletions": dels, "diff": diff[:MAX_DIFF], "diff_truncated": len(diff) > MAX_DIFF}


def op_export(spec: dict) -> dict:
    """The files of a job's branch, as committed (no .git, nothing uncommitted), in
    a fresh <project>/preview/<id>/src: the preview build runs there, never in the
    job's workspace."""
    import tarfile

    d = project_dir(spec)
    repo = d / "repo"
    folder = str(spec.get("folder") or int(spec["job_id"]))      # a job's id, or push-<task> for a push's build
    if not re.fullmatch(r"[0-9]{1,12}|push-[0-9]{1,12}", folder):
        raise TaskError("invalid export folder")
    branch = checked_branch(spec["branch"])
    head = rev(f"refs/heads/{branch}", str(repo))
    if head is None:
        raise TaskError(f"the branch {branch} is not in the project's repository yet"
                        + (": it arrives when a run of the job ends" if folder.isdigit() else ""))
    target = d / "preview" / folder
    if target.exists():
        shutil.rmtree(target)
    src = target / "src"
    src.mkdir(parents=True)
    archive = target / "src.tar"
    with open(archive, "wb") as out:
        p = subprocess.run(["git", *NO_HOOKS, "archive", "--format=tar", head], cwd=str(repo), env=git_env(False),
                           stdout=out, stderr=subprocess.PIPE, timeout=600)
    if p.returncode != 0:
        raise TaskError("git archive failed: " + p.stderr.decode(errors="replace").strip()[-300:])
    with tarfile.open(archive) as tar:
        tar.extractall(src, filter="data")       # no absolute paths, no links out of src
    archive.unlink()
    return {"dir": str(src), "head": head}


PUSH_PREFIX = "agentopolis/"
MAX_TITLE = 200
MAX_BODY = 20_000
MR_RE = re.compile(r"https://\S+?/-/merge_requests/\d+")
MR_NEW_RE = re.compile(r"https://\S+?/-/merge_requests/new\?\S+")
GH_NEW_RE = re.compile(r"https://github\.com/\S+?/pull/new/\S+")
GITHUB_API = os.environ.get("CITY_GITHUB_API", "https://api.github.com")


def push_branch_name(raw: str) -> str:
    """The remote branch: always under agentopolis/, so a push never lands on a branch
    a person works on."""
    name = (raw or "").strip().strip("/")
    if not name.startswith(PUSH_PREFIX):
        name = PUSH_PREFIX + name
    return checked_branch(name)


def push_options(host: str, default: str, title: str, body: str) -> list[str]:
    """GitLab opens (or updates) the merge request from the push itself. A push option
    is one line: the description's line breaks become <br>."""
    if host != "gitlab.com":
        return []
    one_line = "<br>".join(body.splitlines())[:MAX_BODY]
    return ["-o", "merge_request.create", "-o", f"merge_request.target={default}",
            "-o", f"merge_request.title={title}", "-o", f"merge_request.description={one_line}",
            "-o", "merge_request.remove_source_branch"]


def remote_links(text: str) -> dict:
    """The links a GitLab or GitHub remote prints after a push."""
    out: dict = {}
    m = MR_RE.search(text)
    if m:
        out["pull_request"] = m.group(0)
    for rx in (MR_NEW_RE, GH_NEW_RE):
        m = rx.search(text)
        if m:
            out["create_link"] = m.group(0)
    return out


def github_pull_request(path: str, token: str, head: str, base: str, title: str, body: str) -> str:
    """Open a pull request with the REST API (an HTTPS token with Pull requests: write),
    or find the open one for this branch. Returns its URL."""
    repo = re.sub(r"\.git$", "", path)
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo):
        raise TaskError("the GitHub repository path is not owner/repo")
    owner = repo.split("/")[0]
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "agentopolis-city",
               "Content-Type": "application/json"}

    def call(method: str, url: str, data: dict | None = None):
        req = urllib.request.Request(url, method=method, headers=headers,
                                     data=json.dumps(data).encode() if data is not None else None)
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read() or b"null")

    try:
        made = call("POST", f"{GITHUB_API}/repos/{repo}/pulls",
                    {"title": title, "head": head, "base": base, "body": body, "maintainer_can_modify": False})
        return str(made["html_url"])
    except urllib.error.HTTPError as exc:
        detail = exc.read(4000).decode(errors="replace")
        if exc.code == 422 and "already exists" in detail:
            query = urllib.parse.urlencode({"head": f"{owner}:{head}", "state": "open"})
            found = call("GET", f"{GITHUB_API}/repos/{repo}/pulls?{query}")
            if isinstance(found, list) and found:
                return str(found[0]["html_url"])
        raise TaskError(f"GitHub refused the pull request (HTTP {exc.code}): {detail[:300]}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        raise TaskError(f"GitHub's API did not answer: {type(exc).__name__}") from None


def op_push(spec: dict) -> dict:
    d = project_dir(spec)
    repo = d / "repo"
    try:
        url = parse_git_url(spec.get("url", ""), spec.get("allowed_hosts", []))
    except UrlError as exc:
        raise TaskError(str(exc)) from None
    source = checked_branch(spec.get("source") or "")
    target = push_branch_name(spec.get("branch") or source)
    default = checked_branch(spec.get("default_branch") or "main")
    if target == default:
        raise TaskError("the city never pushes the default branch: pick a branch name of its own")
    title = " ".join(str(spec.get("title") or "").split())[:MAX_TITLE]
    body = str(spec.get("description") or "")[:MAX_BODY]
    if not title:
        raise TaskError("a pull request needs a title")
    head = rev(f"refs/heads/{source}", str(repo))
    if head is None:
        raise TaskError(f"no branch {source} in the project's repository")
    if spec.get("expect_head") and spec["expect_head"] != head:
        raise TaskError(f"{source} moved while it was being built: ask again")

    # A bare copy of the one branch, fetched through upload-pack: nothing of repo's
    # config (which the planner can write) applies while the credential is here.
    bare = TMP / "city-push.git"
    if bare.exists():
        shutil.rmtree(bare)
    git("init", "--quiet", "--bare", str(bare))
    git("config", "core.hooksPath", "/dev/null", cwd=str(bare))
    git("fetch", "--quiet", "--no-tags", "--", f"file://{repo}", f"+refs/heads/{source}:refs/heads/{target}",
        cwd=str(bare), timeout=600)
    head = rev(f"refs/heads/{target}", str(bare)) or head
    if spec.get("expect_head") and spec["expect_head"] != head:
        raise TaskError(f"{source} moved while it was being built: ask again")

    cmd = ["git", *NO_HOOKS, "push", "--porcelain", *push_options(url.host, default, title, body), "--", url.url,
           f"refs/heads/{target}:refs/heads/{target}"]
    try:
        p = subprocess.run(cmd, cwd=str(bare), env=git_env(True), timeout=600, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        raise TaskError("git push timed out after 600 s") from None
    remote = (p.stderr or "") + "\n" + (p.stdout or "")
    if p.returncode != 0:
        lines = [ln for ln in remote.splitlines() if ln.strip()][-6:]
        hint = ""
        if "non-fast-forward" in remote or "[rejected]" in remote:
            hint = " The remote branch has commits this one lacks: never forced. Use a new branch name."
        elif "denied" in remote.lower() or "permission" in remote.lower() or "403" in remote:
            hint = " The credential cannot write: give the deploy key write access, or use a token that can push."
        raise TaskError("git push failed: " + " / ".join(lines)[-800:] + hint)
    shutil.rmtree(bare, ignore_errors=True)

    out = {"pushed": True, "branch": target, "head": head, "target": default, **remote_links(remote)}
    cred = load_credential()
    if url.host == "github.com" and cred and cred["kind"] == "token":
        out["pull_request"] = github_pull_request(url.path, str(cred.get("token", "")), target, default, title, body)
    if not out.get("pull_request"):
        if url.host == "github.com":
            out["create_link"] = (f"https://github.com/{re.sub(r'[.]git$', '', url.path)}/compare/"
                                  f"{urllib.parse.quote(default)}...{urllib.parse.quote(target)}?expand=1")
            out["note"] = ("pushed. A deploy key cannot open a pull request on GitHub: open it with create_link, or"
                           " save an HTTPS token with Contents and Pull requests write access.")
        else:
            out["note"] = "pushed, but the remote opened no merge request: open it with create_link."
    return out


def op_publish(spec: dict) -> dict:
    """Self-publish (the city's own project only): push one deployed commit to its own branch
    agentopolis/release-<commit> and open a pull request into the default branch (GitHub with a
    token; otherwise a create link). The default branch itself is never pushed, so a protected
    branch works. The commit must be on the local default branch."""
    d = project_dir(spec)
    repo = d / "repo"
    try:
        url = parse_git_url(spec.get("url", ""), spec.get("allowed_hosts", []))
    except UrlError as exc:
        raise TaskError(str(exc)) from None
    default = checked_branch(spec.get("default_branch") or "main")
    commit = str(spec.get("commit") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise TaskError("publish needs a full commit id")
    tip = rev(f"refs/heads/{default}", str(repo))
    if tip is None:
        raise TaskError(f"no branch {default} in the project's repository")
    check = subprocess.run(["git", "merge-base", "--is-ancestor", commit, tip], cwd=str(repo), env=git_env(False),
                           capture_output=True, timeout=60)
    if check.returncode != 0:
        raise TaskError(f"{commit[:10]} is not on the local {default}: refusing to publish it")
    bare = TMP / "city-publish.git"
    if bare.exists():
        shutil.rmtree(bare)
    git("init", "--quiet", "--bare", str(bare))
    git("config", "core.hooksPath", "/dev/null", cwd=str(bare))
    git("fetch", "--quiet", "--no-tags", "--", f"file://{repo}", f"+refs/heads/{default}:refs/heads/local",
        cwd=str(bare), timeout=600)
    target = f"agentopolis/release-{commit[:10]}"
    title = f"City release {commit[:10]}"
    body = (spec.get("description") or f"Deployed on the live city and ran {spec.get('hours', 24)} h without a "
            "failed patch run. Merge to publish it.")
    cmd = ["git", *NO_HOOKS, "push", "--porcelain", *push_options(url.host, default, title, body), "--", url.url,
           f"{commit}:refs/heads/{target}"]
    try:
        p = subprocess.run(cmd, cwd=str(bare), env=git_env(True), timeout=600, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except subprocess.TimeoutExpired:
        raise TaskError("git push timed out after 600 s") from None
    remote = (p.stderr or "") + "\n" + (p.stdout or "")
    shutil.rmtree(bare, ignore_errors=True)
    if p.returncode != 0:
        lines = [ln for ln in remote.splitlines() if ln.strip()][-6:]
        hint = ""
        if "non-fast-forward" in remote or "[rejected]" in remote or "fetch first" in remote:
            hint = " The release branch already exists with other commits. Never forced."
        raise TaskError("publish failed: " + " / ".join(lines)[-800:] + hint)
    out = {"published": True, "commit": commit, "branch": target, "target": default, **remote_links(remote)}
    cred = load_credential()
    if url.host == "github.com" and cred and cred["kind"] == "token":
        out["pull_request"] = github_pull_request(url.path, str(cred.get("token", "")), target, default, title, body)
    if not out.get("pull_request") and url.host == "github.com":
        out["create_link"] = (f"https://github.com/{re.sub(r'[.]git$', '', url.path)}/compare/"
                              f"{urllib.parse.quote(default)}...{urllib.parse.quote(target)}?expand=1")
    return out


CHECK_BRANCH = "agentopolis/credential-check"
REFUSED_RE = re.compile(
    r"permission to .* denied|permission denied|access denied|\b40[13]\b|authentication failed|"
    r"read-only|not allowed to push|write access|repository not found|"
    r"you are not allowed|insufficient|forbidden|invalid username or token|deploy key", re.I)
NETWORK_RE = re.compile(
    r"could not resolve|resolve host|timed out|timeout|connection (refused|reset|closed)|network is unreachable|"
    r"no route to host|temporary failure|ssl|tls|early eof|\b50[0-4]\b|unable to connect|"
    r"remote end hung up|broken pipe|rpc failed", re.I)


def scrub(text: str, secrets: list[str] | None = None) -> str:
    """A message with every secret value, key block and URL password removed."""
    for secret in secrets or []:
        # the whole value, and each line of it (a key's body), in case git quotes only a part
        for part in [secret.strip(), *secret.strip().splitlines()]:
            if len(part.strip()) >= 4:
                text = text.replace(part.strip(), "***")
    text = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", "***", text, flags=re.S)
    return re.sub(r"(://[^/\s:@]*):[^/\s@]+@", r"\1:***@", text)


def op_pushcheck(spec: dict) -> dict:
    """Can the credential push? A dry run of a push to agentopolis/credential-check: it asks the
    remote for write access and writes nothing. A refusal is the verdict "refused"; a network
    problem is "unreachable", never a verdict on the credential."""
    d = project_dir(spec)
    repo = d / "repo"
    try:
        url = parse_git_url(spec.get("url", ""), spec.get("allowed_hosts", []))
    except UrlError as exc:
        raise TaskError(str(exc)) from None
    default = checked_branch(spec.get("default_branch") or "main")
    cred = load_credential()
    if cred is None:
        raise TaskError("the project has no readable git credential")
    secrets = [str(cred.get(k, "")) for k in ("token", "private_key", "passphrase")]
    kind = cred["kind"]
    head = rev(f"refs/heads/{default}", str(repo))
    if head is None:
        raise TaskError(f"no branch {default} in the project's repository")
    bare = TMP / "city-pushcheck.git"
    if bare.exists():
        shutil.rmtree(bare)
    try:
        git("init", "--quiet", "--bare", str(bare))
        git("config", "core.hooksPath", "/dev/null", cwd=str(bare))
        git("fetch", "--quiet", "--no-tags", "--", f"file://{repo}", f"+refs/heads/{default}:refs/heads/check",
            cwd=str(bare), timeout=600)
        cmd = ["git", *NO_HOOKS, "push", "--dry-run", "--porcelain", "--", url.url,
               f"refs/heads/check:refs/heads/{CHECK_BRANCH}"]
        try:
            p = subprocess.run(cmd, cwd=str(bare), env=git_env(True), timeout=120, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except subprocess.TimeoutExpired:
            return {"verdict": "unreachable", "kind": kind, "message": "the remote did not answer within 120 s"}
    finally:
        shutil.rmtree(bare, ignore_errors=True)
    if p.returncode == 0:
        return {"verdict": "ok", "kind": kind, "message": ""}
    lines = [ln for ln in ((p.stderr or "") + "\n" + (p.stdout or "")).splitlines() if ln.strip()]
    message = scrub(" / ".join(lines[-4:]), secrets)[-500:]
    refused = bool(REFUSED_RE.search(message)) and not NETWORK_RE.search(message)
    return {"verdict": "refused" if refused else "unreachable", "kind": kind, "message": message}


OPS = {"check": op_check, "clone": op_clone, "init": op_init, "prepare": op_prepare, "collect": op_collect,
       "release": op_release, "forget": op_forget,
       "export": op_export, "push": op_push, "publish": op_publish, "pushcheck": op_pushcheck}


def run(spec: dict) -> dict:
    op = OPS.get(spec.get("op", ""))
    if op is None:
        raise TaskError(f"unknown operation {spec.get('op')!r}")
    return op(spec)


def main() -> int:
    if sys.argv[1:2] == ["credential"]:
        return credential_helper(sys.argv[2] if len(sys.argv) > 2 else "")
    os.umask(0o007)  # group-writable: the city user on the host shares group 0 with the containers
    try:
        spec = json.loads(os.environ.get("CITY_TASK", "{}"))
        result = run(spec)
    except TaskError as exc:
        print("CITY-ERROR " + str(exc)[:1000], flush=True)
        return 1
    except Exception as exc:  # noqa: BLE001 - report, never hang
        print(f"CITY-ERROR {type(exc).__name__}: {str(exc)[:500]}", flush=True)
        return 1
    print("CITY-RESULT " + json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
