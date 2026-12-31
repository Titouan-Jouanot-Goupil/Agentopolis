"""Git in short-lived containers (city.projects.gittask): clone, prepare, collect, push; preview
builds and service restarts asked for on the website."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import shutil
import time
from pathlib import Path

from city.dispatcher.docker import Mount, RunSpec
from city.dispatcher.live import service_of
from city.dispatcher.previews import PreviewError, build_tree, run_preview
from city.projects import credentials
from city.dispatcher.helpers import mem_available_mb, parse_task_output, tail_lines

log = logging.getLogger("city.dispatcher")
MAX_GIT_TASKS = 2
GIT_TIMEOUTS = {"check": 120, "clone": 1800, "init": 60, "prepare": 900, "collect": 300, "export": 600, "push": 900,
                "publish": 900, "pushcheck": 300, "release": 900, "forget": 120}
REPO_WRITERS = {"prepare", "collect", "release", "forget"}    # git tasks that write in <project>/repo
CREDENTIAL_TARGET = "/run/city-git/credential.json"   # where a git container finds its credential


class GitRuns:
    """Part of the Dispatcher (service.py), which holds the state these methods read."""

    async def start_restarts(self) -> None:
        if self.restarts:
            return
        task = await self.records.stask_claim(("restart",), exclude_requested_by=("watchdog",))
        if task:
            t = asyncio.create_task(self.run_restart(task))
            self.restarts.add(t)
            t.add_done_callback(self.restarts.discard)

    async def run_restart(self, task: dict) -> None:
        service = str((task.get("options") or {}).get("service") or "")
        project = self.settings.compose_project
        try:
            found = [c for c in await self.docker.list(f"com.docker.compose.project={project}")
                     if service_of(c) == service]          # never a job container from a compose-built image
            if not found:
                await self.records.stask_finish(task["id"], False, f"no container for the service {service!r}")
                return
            await self.records.event(None, None, "service restarted", {"service": service, "by": task["requested_by"]})
            if service == "dispatcher":
                # Restarting itself: the task is done before the restart stops this process.
                await self.records.stask_finish(task["id"], True)
                log.info("restarting the dispatcher, as %s asked", task["requested_by"])
            for c in found:
                await self.docker.restart(c["Id"])
            await self.records.stask_finish(task["id"], True)
            log.info("service %s restarted, as %s asked", service, task["requested_by"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("restart of %s failed: %s", service, exc)
            await self.records.stask_finish(task["id"], False, f"{type(exc).__name__}: {exc}"[:500])

    async def start_previews(self) -> None:
        if await self.records.city_paused() or await self.records.claims_paused():
            return
        while self.busy() < self.settings.max_running:
            avail = mem_available_mb()
            if avail is not None and avail < self.settings.preview_memory_mb + self.settings.memory_reserve_mb:
                self.warn_once("preview-memory", "a preview waits for memory: %s MB available", avail)
                return
            self._warned.discard("preview-memory")
            p = await self.records.preview_claim()
            if not p:
                return
            log.info("job %s: building its preview", p["job_id"])
            self.previews[p["job_id"]] = asyncio.create_task(self.run_preview(p))

    async def run_preview(self, p: dict) -> None:
        job_id = p["job_id"]
        try:
            await run_preview(self, p)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("job %s: preview build failed", job_id)
            if not self.stopping:
                await self.records.preview_finish(job_id, False, "", f"dispatcher error: {type(exc).__name__}: {exc}")
        finally:
            self.previews.pop(job_id, None)
            self.wake.set()

    async def git(self, op: str, spec: dict, pdir: Path | None, *, network: bool,
                  on_progress=None, credential: str | None = None) -> tuple[bool, dict | str, str]:
        """One git operation; those that write in a project's repository go one after the other
        (two fetches at once fail on "cannot lock ref")."""
        if op not in REPO_WRITERS:
            return await self._git(op, spec, pdir, network=network, on_progress=on_progress, credential=credential)
        async with self.repo_locks.setdefault(str(pdir), asyncio.Lock()):
            return await self._git(op, spec, pdir, network=network, on_progress=on_progress, credential=credential)

    async def _git(self, op: str, spec: dict, pdir: Path | None, *, network: bool,
                   on_progress=None, credential: str | None = None) -> tuple[bool, dict | str, str]:
        """Run one git operation in a short-lived container. Returns (ok, result or error, progress).
        A credential (a saved one's name) is mounted read-only, alone, for a private repository."""
        task = {"op": op, **spec}
        mounts = []
        env = {"CITY_TASK": json.dumps(task), "HOME": "/tmp", "CITY_PROJECTS_DIR": str(self.projects_root)}
        if credential and network:
            try:
                cred_path = credentials.path_of(self.settings.git_credentials_dir, credential)
            except credentials.CredentialError:
                return False, (f"the git credential {credential!r} is gone: pick another one on the project's page"
                               " (Settings, Git credentials)"), ""
            mounts.append(Mount(str(cred_path), CREDENTIAL_TARGET, read_only=True))
            env["CITY_GIT_CREDENTIAL"] = CREDENTIAL_TARGET
        if pdir is not None:
            pdir.mkdir(mode=0o770, exist_ok=True)
            task["project_dir"] = str(pdir)
            env["CITY_TASK"] = json.dumps(task)
            mounts.append(Mount(str(pdir), str(pdir)))
        rs = RunSpec(
            image=self.settings.git_image,
            cmd=["python", "-m", "city.projects.gittask"],
            env=env,
            mounts=mounts,
            network=self.net("egress") if network else "none",
            memory_mb=512,
            labels={"city.role": "git", "city.op": op},
        )
        cid = await self.docker.create(f"city-git-{op}-{secrets.token_hex(4)}", rs.to_api())
        try:
            await self.docker.start(cid)
            waiter = asyncio.create_task(self.docker.wait(cid))
            deadline = time.monotonic() + GIT_TIMEOUTS.get(op, 600)
            while True:
                done, _ = await asyncio.wait({waiter}, timeout=1.0)
                if done:
                    break
                if on_progress:
                    _, err = await self.docker.logs(cid, tail=200)
                    await on_progress(tail_lines(err, 30))
                if time.monotonic() > deadline:
                    await self.docker.kill(cid)
                    await waiter
                    return False, f"git {op} took longer than {GIT_TIMEOUTS.get(op)} s", ""
            stdout, stderr = await self.docker.logs(cid)
        finally:
            await self.remove_quietly(cid)
        ok, result, error = parse_task_output(stdout)
        return ok, (result if ok else error), tail_lines(stderr, 30)

    async def run_push(self, tid: int, project: dict, args: dict, pdir: Path) -> None:
        """Build the branch (when the project has a build command), then push it to a branch
        of the remote and open a pull request, with the project's saved credential."""
        lines: list[str] = []

        async def say(text: str) -> None:
            lines.append(text)
            await self.records.task_output(tid, "\n".join(lines)[-20_000:])

        async def show(text: str) -> None:
            await self.records.task_output(tid, "\n".join(lines + [text])[-20_000:])

        async def fail(message: str) -> None:
            await self.records.task_finish(tid, False, "\n".join(lines)[-20_000:], None, message[:1000])
            log.info("project %s: push %s refused: %s", project["name"], tid, message.splitlines()[0])

        if not project.get("allow_pull_requests"):
            return await fail("pull requests are off for this project: an admin turns them on on its page")
        if not project.get("repo_url"):
            return await fail("the project has no remote repository")
        if not project.get("credential"):
            return await fail("the project has no saved git credential: an admin picks one that can write")
        source = str(args.get("source") or project.get("default_branch") or "main")
        expect = None
        if project.get("output_dir") is not None and (project.get("build_cmd") or "").strip():
            await say(f"building {source} first: a branch that does not build is never pushed")
            ok, res, _ = await self.git("export", {"folder": f"push-{tid}", "branch": source}, pdir, network=False)
            if not ok:
                return await fail(str(res))
            src, expect = Path(res["dir"]), res["head"]
            await say(f"commit {expect[:12]}")
            try:
                await build_tree(self, project, src, say, lines, show, f"city-pushbuild-{tid}",
                                 {"city.role": "build", "city.project": project["name"]})
            except PreviewError as exc:
                return await fail(f"{exc}: nothing was pushed")
            finally:
                await asyncio.to_thread(shutil.rmtree, src.parent, True)
            await say("build passed")
        await say(f"pushing {source}")
        ok, res, out = await self.git("push", {
            "url": project["repo_url"], "allowed_hosts": self.settings.git_hosts, "source": source,
            "branch": args.get("branch") or "", "default_branch": project.get("default_branch") or "main",
            "title": args.get("title") or "", "description": args.get("description") or "", "expect_head": expect,
        }, pdir, network=True, credential=project.get("credential"))
        if not ok:
            return await fail(str(res))
        await say(res.get("pull_request") or res.get("create_link") or "pushed")
        await self.records.task_finish(tid, True, "\n".join(lines)[-20_000:], res, None)
        await self.records.event(None, None, "pull_request", {"project": project["name"], "task": tid,
                                                              "branch": res.get("branch"),
                                                              "url": res.get("pull_request") or res.get("create_link")})
        log.info("project %s: %s pushed (%s)", project["name"], res.get("branch"),
                 res.get("pull_request") or res.get("create_link") or "no link")

    async def delete_project_folder(self, name: str) -> tuple[bool, str]:
        """Remove a deleted project's folder, unless a new project took the name meanwhile."""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
            return False, "invalid project name"
        if await self.records.project_by_name(name):
            return False, f"a project named {name} exists again: its folder is kept"
        target = self.projects_root / name
        if not target.exists():
            return True, "no folder to remove"
        if target.is_symlink() or target.resolve().parent != self.projects_root.resolve():
            return False, "refusing to remove a path outside the projects folder"
        await asyncio.to_thread(shutil.rmtree, target)    # fd-based: never follows symlinks
        log.info("project folder %s removed", target)
        return True, f"removed {target}"

    async def start_git_tasks(self) -> None:
        while len(self.git_tasks) < MAX_GIT_TASKS:
            task = await self.records.task_claim()
            if not task:
                return
            self.git_tasks[task["id"]] = asyncio.create_task(self.run_git_task(task))

    async def run_git_task(self, task: dict) -> None:
        tid = task["id"]
        try:
            await self._run_git_task(task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("git task %s failed", tid)
            await self.records.task_finish(tid, False, "", None, f"{type(exc).__name__}: {exc}"[:1000])
            if task["project_id"] and task["kind"] in ("clone", "init"):
                await self.records.project_set_repo(task["project_id"], "failed")
        finally:
            self.git_tasks.pop(tid, None)

    async def _run_git_task(self, task: dict) -> None:
        tid, kind, args = task["id"], task["kind"], task["args"]
        hosts = self.settings.git_hosts
        last = [0.0]

        async def progress(text: str) -> None:
            if time.monotonic() - last[0] >= 1.0:
                last[0] = time.monotonic()
                await self.records.task_output(tid, text)

        if kind == "check":
            ok, res, out = await self.git("check", {"url": args.get("url", ""), "allowed_hosts": hosts}, None,
                                          network=True, credential=args.get("credential"))
            await self.records.task_finish(tid, ok, out, res if ok else None, None if ok else str(res))
            return

        if kind == "delete":
            ok, msg = await self.delete_project_folder(str(args.get("name", "")))
            await self.records.task_finish(tid, ok, msg, None, None if ok else msg)
            return

        project = await self.records.project_get(task["project_id"]) if task["project_id"] else None
        if project is None:
            await self.records.task_finish(tid, False, "", None, "the project no longer exists")
            return
        pdir = self.projects_root / project["name"]
        if kind == "push":
            await self.run_push(tid, project, args, pdir)
            return
        if kind == "clone":
            ok, res, out = await self.git("clone", {"url": project["repo_url"], "allowed_hosts": hosts,
                                                    "branch": args.get("branch")},
                                          pdir, network=True, on_progress=progress, credential=project.get("credential"))
        else:
            ok, res, out = await self.git("init", {"branch": args.get("branch") or "main"}, pdir, network=False)
        await self.records.task_finish(tid, ok, out, res if ok else None, None if ok else str(res))
        await self.records.project_set_repo(project["id"], "ready" if ok else "failed",
                                            res.get("default_branch") if ok else None)
        log.info("project %s: %s %s", project["name"], kind, "done" if ok else f"failed: {res}")
        self.wake.set()
