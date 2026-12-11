"""Fast-forward the city repository to a cooled-down public release tag."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from city.security.compose import APP, run


@dataclass
class UpdateResult:
    applied: bool = False
    notice: str = ""
    lines: list[str] = field(default_factory=list)


async def apply(repo: str, release: dict, *, mode: str, workdir: Path = APP,
                now: datetime | None = None, paused: bool = False, patch_running: bool = False,
                remote_url: str | None = None) -> UpdateResult:
    """Apply an eligible tag without ever overwriting local or dirty work."""
    result = UpdateResult()

    def note(message: str) -> None:
        result.lines.append(message)

    version = str(release.get("version") or "")
    tag = str(release.get("tag") or (f"v{version}" if version else ""))
    ends = release.get("cooldown_ends")
    if isinstance(ends, str):
        try:
            ends = datetime.fromisoformat(ends.replace("Z", "+00:00"))
        except ValueError:
            ends = None
    now = now or datetime.now(UTC)
    if mode != "auto":
        note(f"self-update: mode is {mode}; no git change")
        return result
    if not repo or not tag or not ends or not isinstance(ends, datetime) or ends > now:
        note("self-update: no eligible release past its cool-down; no git change")
        return result
    if paused:
        note("self-update: city is paused; update skipped")
        return result
    if patch_running:
        note("self-update: a patch run is already running; update skipped")
        return result

    code, out = await run(["git", "status", "--porcelain"], cwd=workdir, timeout=30)
    note("self-update: checked worktree status")
    if code or out.strip():
        result.notice = f"City release {version}: worktree is dirty; update by hand"
        note(f"self-update stopped: {result.notice}")
        return result
    remote = remote_url or f"https://github.com/{repo}.git"
    note(f"self-update: fetching public tag {tag} from {remote}")
    code, out = await run(["git", "fetch", "--no-tags", remote, f"refs/tags/{tag}"],
                          cwd=workdir, timeout=300)
    note(out or f"self-update: fetch exited {code}")
    if code:
        result.notice = f"City release {version}: could not fetch tag; update by hand"
        return result
    code, out = await run(["git", "merge-base", "--is-ancestor", "HEAD", "FETCH_HEAD"], cwd=workdir, timeout=30)
    note(f"self-update: checked whether HEAD is an ancestor of {tag} (exit {code})")
    if code != 0:
        result.notice = f"local commits not in release {version}: update by hand"
        note(f"self-update stopped: {result.notice}")
        return result
    code, out = await run(["git", "merge", "--ff-only", "FETCH_HEAD"], cwd=workdir, timeout=60)
    note(out or f"self-update: fast-forward merge exited {code}")
    if code:
        result.notice = f"City release {version}: fast-forward failed; update by hand"
        return result
    result.applied = True
    note(f"self-update: fast-forwarded city repo to {tag}")
    return result
