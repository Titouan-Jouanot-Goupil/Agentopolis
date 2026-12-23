"""The docker and docker compose CLIs, pinned in the security image, run on the
city user's rootless daemon (its socket is mounted at /var/run/docker.sock).

Builds come from a clean clone of the repo's HEAD, never from the working
tree: a half-done change in /srv/city/app is never built or rolled out at
night. The clone's compose.yaml also drives the rollout, so what runs is what
is committed.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

APP = Path(os.environ.get("CITY_APP", "/srv/city/app"))
WORKDIR = Path(os.environ.get("CITY_SECURITY_DIR", "/srv/city/security"))
PROJECT = "city"


class ComposeError(Exception):
    pass


def cli_env() -> dict:
    """XDG_RUNTIME_DIR is the host's: compose.yaml uses it for the dispatcher's socket."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env.setdefault("DOCKER_HOST", "unix:///var/run/docker.sock")
    env["DOCKER_CONFIG"] = env.get("DOCKER_CONFIG") or "/tmp/docker-config"
    env["BUILDX_NO_DEFAULT_ATTESTATIONS"] = "1"
    env["HOME"] = env.get("HOME") if env.get("HOME", "/nonexistent") != "/nonexistent" else "/tmp"
    return env


async def run(cmd: list[str], *, cwd: Path | None = None, timeout: float = 600, stdin: bytes | None = None,
              log=None, env: dict | None = None, keep: int | None = 400) -> tuple[int, str]:
    """Run a command; output (stdout and stderr) goes line by line to log(str).
    The last `keep` lines are returned (None: all of them)."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(cwd) if cwd else None, env={**cli_env(), **(env or {})},
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    lines: list[str] = []

    async def pump() -> None:
        if stdin is not None:
            proc.stdin.write(stdin)
            await proc.stdin.drain()
            proc.stdin.close()
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            lines.append(line)
            if keep is not None:
                del lines[:-keep]
            if log:
                log(line)
        await proc.wait()

    try:
        await asyncio.wait_for(pump(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "\n".join(lines + [f"timed out after {timeout:.0f} s"])
    return proc.returncode, "\n".join(lines)


class Compose:
    """docker compose on one project directory (the clean clone) and its files."""

    def __init__(self, project_dir: Path, files: list[Path] | None = None, project: str | None = None,
                 env_file: Path | None = None):
        self.dir = project_dir
        self.files = files or [project_dir / "compose.yaml"]
        self.project = project
        self.env_file = env_file

    def base(self) -> list[str]:
        cmd = ["docker", "compose", "--project-directory", str(self.dir), "--progress", "plain"]
        for f in self.files:
            cmd += ["-f", str(f)]
        if self.project:
            cmd += ["-p", self.project]
        if self.env_file and self.env_file.is_file():
            cmd += ["--env-file", str(self.env_file)]
        return cmd

    async def __call__(self, *args: str, timeout: float = 600, log=None, env: dict | None = None,
                       stdin: bytes | None = None) -> tuple[int, str]:
        return await run(self.base() + list(args), cwd=self.dir, timeout=timeout, log=log, env=env, stdin=stdin)

    async def config(self) -> dict:
        from city.security.images import profile_args

        code, out = await run(self.base() + profile_args() + ["config", "--format", "json"],
                              cwd=self.dir, timeout=60, keep=None)
        if code != 0:
            raise ComposeError("docker compose config failed: " + out[-500:])
        try:
            data, _ = json.JSONDecoder().raw_decode(out, out.index("{"))
        except ValueError as exc:
            raise ComposeError(f"docker compose config printed no JSON: {exc}: {out[:300]}") from None
        return data


async def changed_between(repo: Path, old: str, new: str, *paths: str) -> bool:
    """True when `git diff` between two commits touches any of `paths`."""
    cmd = ["git", "-C", str(repo), "diff", "--name-only", old, new]
    if paths:
        cmd += ["--", *paths]
    code, out = await run(cmd, timeout=30)
    return code == 0 and bool(out.strip())


async def clean_clone(log=None) -> tuple[Path, str]:
    """A fresh clone of /srv/city/app's HEAD in /srv/city/security/build/src, with
    the repo's git-ignored .env next to it. Returns (path, commit)."""
    dest = WORKDIR / "build" / "src"
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # The repo belongs to the city user, not to this container's user. `git -c
    # safe.directory=...` does not reach the upload-pack of a local clone (git
    # clears GIT_CONFIG_PARAMETERS for it); a global config file does.
    gitconfig = dest.parent / "gitconfig"
    gitconfig.write_text(f"[safe]\n\tdirectory = {APP}\n\tdirectory = {APP}/.git\n")
    code, out = await run(["git", "clone", "--quiet", "--no-hardlinks", str(APP), str(dest)],
                          timeout=300, log=log, env={"GIT_CONFIG_GLOBAL": str(gitconfig)})
    if code != 0:
        raise ComposeError("git clone of the city's repo failed: " + out[-400:])
    code, sha = await run(["git", "-C", str(dest), "rev-parse", "HEAD"], timeout=30)
    if code != 0:
        raise ComposeError("no HEAD in the clone: " + sha[-200:])
    if (APP / ".env").is_file():
        shutil.copyfile(APP / ".env", dest / ".env")
    return dest, sha.strip()
