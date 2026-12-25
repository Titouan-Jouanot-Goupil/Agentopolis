"""city web | city dispatcher | city health [--dispatcher] | city migrate
city admin create|list|reset-password|delete
city project list|clone|new

The admin commands are the only way to create or change an admin.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import re
import sys
from datetime import UTC, datetime

from city.auth import passwords
from city.config import ConfigError, Settings, load_settings

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")


class CliError(Exception):
    pass


# ---- storage wiring (tests replace open_store) ----

async def open_store(settings: Settings):
    from city.db import PgStore, make_pool, migrate

    pool = make_pool(settings.dsn(), min_size=1, max_size=2)
    await pool.open(wait=True, timeout=30)
    async with pool.connection() as conn:
        await migrate(conn)
    return PgStore(pool), pool.close


# ---- admin commands ----

def ask_password(name: str) -> str:
    """Ask twice, re-asking until the password meets the rule and both match."""
    if not sys.stdin.isatty():
        raise CliError("no terminal: run with a TTY (docker compose exec allocates one), or use --generate")
    print(f"Password for {name}: at least {passwords.MIN_LENGTH} characters, with letters, digits and symbols.")
    for _ in range(3):
        first = getpass.getpass("Password: ")
        bad = passwords.problems(first)
        if bad:
            print("Refused. The password needs: " + "; ".join(bad) + ".", file=sys.stderr)
            continue
        if getpass.getpass("Again: ") != first:
            print("Refused. The two passwords differ.", file=sys.stderr)
            continue
        return first
    raise CliError("no valid password after 3 tries")


def check_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise CliError("invalid name: use 1 to 32 lowercase letters, digits, '.', '_' or '-', starting with a letter or digit")
    return name


def choose_password(args, password_input) -> tuple[str, bool]:
    if args.generate:
        return passwords.generate_password(), True
    return password_input(args.name), False


async def admin_create(store, args, password_input=ask_password) -> int:
    name = check_name(args.name)
    if await store.admin_get(name):
        raise CliError(f"admin {name!r} already exists")
    pw, generated = choose_password(args, password_input)
    if passwords.problems(pw):  # defence in depth: the rule holds whatever the input path
        raise CliError("password refused: " + "; ".join(passwords.problems(pw)))
    role = "member" if getattr(args, "member", False) else "admin"
    if not await store.admin_create(name, passwords.hash_password(pw), datetime.now(UTC), role):
        raise CliError(f"admin {name!r} already exists")
    print(f"{'Member' if role == 'member' else 'Admin'} {name!r} created."
          + (" Members only see their chat page: they can never change the city." if role == "member" else ""))
    if generated:
        print_generated(pw)
    return 0


async def admin_reset(store, args, password_input=ask_password) -> int:
    name = check_name(args.name)
    if not await store.admin_get(name):
        raise CliError(f"no admin named {name!r}")
    pw, generated = choose_password(args, password_input)
    if passwords.problems(pw):
        raise CliError("password refused: " + "; ".join(passwords.problems(pw)))
    await store.admin_set_password(name, passwords.hash_password(pw), datetime.now(UTC))
    print(f"Password of {name!r} changed. Their open sessions were closed.")
    if generated:
        print_generated(pw)
    return 0


async def admin_list(store, args) -> int:
    admins = await store.admin_list()
    if not admins:
        print("No admins yet. Create one with: city admin create <name>")
    for a in admins:
        print(f"{a.name}\t{getattr(a, 'role', 'admin')}\tcreated {a.created_at:%Y-%m-%d %H:%M} UTC")
    return 0


async def admin_delete(store, args, confirm_input=input) -> int:
    name = check_name(args.name)
    if not await store.admin_get(name):
        raise CliError(f"no admin named {name!r}")
    if not args.yes:
        if confirm_input(f"Type the name {name!r} to delete this admin: ").strip() != name:
            raise CliError("not confirmed, nothing deleted")
    await store.admin_delete(name)
    print(f"Admin {name!r} deleted.")
    return 0


def print_generated(pw: str) -> None:
    print("Generated password (shown once, store it in your password manager):")
    print(pw)


# ---- project commands ----

async def open_records(settings: Settings):
    from city.db import make_pool, migrate
    from city.records import Records

    pool = make_pool(settings.dsn(), min_size=1, max_size=2)
    await pool.open(wait=True, timeout=30)
    async with pool.connection() as conn:
        await migrate(conn)
    return Records(pool), pool.close


async def project_list(records, settings: Settings, args) -> int:
    rows = await records.project_list()
    if not rows:
        print("No projects yet. Clone one with: city project clone <url>")
    for p in rows:
        print(f"{p['name']}\t{p['status']}\trepo {p['repo_state']}\t{p['jobs_total']} jobs\t{p['repo_url'] or 'empty'}")
    return 0


async def project_clone(records, settings: Settings, args) -> int:
    from city.projects.urls import UrlError, check_name, parse_git_url

    try:
        url = parse_git_url(args.url, settings.git_hosts)
        name = check_name(args.name or url.suggested_name)
    except UrlError as exc:
        raise CliError(str(exc)) from None
    pid = await records.project_create(name, f"{settings.projects_dir}/{name}", url.url)
    if pid is None:
        raise CliError(f"a project named {name} already exists")
    await records.task_create("clone", {"branch": args.branch} if args.branch else {}, pid)
    print(f"Project {name!r} created; the dispatcher is cloning {url.url}. It starts paused:"
          f" press Start on its page when jobs may run.")
    return 0


async def project_new(records, settings: Settings, args) -> int:
    from city.projects.urls import UrlError, check_name

    try:
        name = check_name(args.name)
    except UrlError as exc:
        raise CliError(str(exc)) from None
    pid = await records.project_create(name, f"{settings.projects_dir}/{name}", None)
    if pid is None:
        raise CliError(f"a project named {name} already exists")
    await records.task_create("init", {"branch": "main"}, pid)
    print(f"Empty project {name!r} created (paused).")
    return 0


PROJECT_COMMANDS = {"list": project_list, "clone": project_clone, "new": project_new}


async def run_project(settings: Settings, args) -> int:
    records, close = await open_records(settings)
    try:
        return await PROJECT_COMMANDS[args.project_command](records, settings, args)
    finally:
        await close()


# ---- web ----

def run_web(settings: Settings) -> int:
    import uvicorn

    from city.db import PgStore, make_pool, migrate
    from city.records import Records
    from city.web.app import create_app

    session_key = settings.secret("session_key")
    pool = make_pool(settings.dsn(), min_size=1, max_size=10)
    store = PgStore(pool)
    records = Records(pool)
    app = None
    tasks: list = []                     # background tasks (kept referenced)

    async def startup():
        await pool.open(wait=True, timeout=60)
        async with pool.connection() as conn:
            applied = await migrate(conn)
        if applied:
            logging.getLogger("city").info("migrations applied: %s", ", ".join(applied))
        from city.config import apply_overrides
        app.app.state.inner.state.settings = apply_overrides(
            app.app.state.inner.state.base_settings, await records.settings_overrides())
        from city.web import pagecheck
        app.app.state.inner.state.live_cache_seconds = 1.5
        tasks.append(asyncio.create_task(pagecheck.snapshot_loop(app, app.app.state.inner)))
        from city import notify_push
        tasks.append(asyncio.create_task(notify_push.outbox_loop(records)))
        tasks.append(asyncio.create_task(pagecheck.loop(app, app.app.state.inner)))   # every page, every 15 min

    app = create_app(settings, store, session_key, records=records, on_startup=startup, on_shutdown=pool.close)
    # 0.0.0.0 inside the container only: compose publishes it on 127.0.0.1 alone.
    uvicorn.run(app, host="0.0.0.0", port=settings.port, proxy_headers=False, server_header=False,
                access_log=True, log_level="info")
    return 0


# ---- dispatcher ----

def run_dispatcher(settings: Settings) -> int:
    import signal

    from city.db import make_pool, migrate
    from city.dispatcher.docker import Docker
    from city.dispatcher.service import Dispatcher
    from city.records import Records

    async def main() -> None:
        os.umask(0o007)   # project folders stay writable for the city group on the host
        pool = make_pool(settings.dsn(), min_size=1, max_size=6)
        await pool.open(wait=True, timeout=120)
        async with pool.connection() as conn:
            await migrate(conn)
        docker = Docker(os.environ.get("CITY_DOCKER_SOCKET", "/var/run/docker.sock"))
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        try:
            await Dispatcher(settings, Records(pool), docker, dsn=settings.dsn()).run(stop)
        finally:
            await docker.close()
            await pool.close()

    asyncio.run(main())
    return 0


# ---- health check (used by Docker) ----

def run_dispatcher_health(max_age: float = 90.0) -> int:
    import time
    from pathlib import Path

    from city.dispatcher.service import HEARTBEAT

    try:
        age = time.time() - Path(HEARTBEAT).stat().st_mtime
    except OSError:
        print("unhealthy: no heartbeat yet", file=sys.stderr)
        return 1
    print(f"heartbeat {age:.0f} s ago")
    return 0 if age < max_age else 1


def run_health(settings: Settings) -> int:
    import json
    import urllib.request

    url = f"http://127.0.0.1:{settings.port}{settings.base_path}/health"
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            body = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1
    print(body)
    return 0 if body.get("status") == "ok" else 1


# ---- entry point ----

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="city", description="Agentopolis command line")
    p.add_argument("--settings", help="path to settings.toml (default: $CITY_SETTINGS or /srv/city/settings.toml)")
    sub = p.add_subparsers(dest="command", required=True)

    web = sub.add_parser("web", help="run the website")
    web.add_argument("--port", type=int)
    web.add_argument("--base-path")

    sub.add_parser("dispatcher", help="run the dispatcher (claims jobs, starts job containers)")
    sub.add_parser("migrate", help="apply database migrations")
    h = sub.add_parser("health", help="exit 0 if the website and its database answer")
    h.add_argument("--dispatcher", action="store_true", help="check the dispatcher's heartbeat instead")

    proj = sub.add_parser("project", help="manage projects")
    psub = proj.add_subparsers(dest="project_command", required=True)
    psub.add_parser("list", help="list projects")
    pc = psub.add_parser("clone", help="clone a repository into a new project (it starts paused)")
    pc.add_argument("url")
    pc.add_argument("--name")
    pc.add_argument("--branch")
    pn = psub.add_parser("new", help="start an empty project")
    pn.add_argument("name")

    admin = sub.add_parser("admin", help="manage admins")
    asub = admin.add_subparsers(dest="admin_command", required=True)
    c = asub.add_parser("create", help="create an admin (or, with --member, a member who can only chat)")
    c.add_argument("name")
    c.add_argument("--member", action="store_true", help="a member: the chat page only, never any change to the city")
    c.add_argument("--generate", action="store_true", help="print a random 32-character password once")
    asub.add_parser("list", help="list admins")
    r = asub.add_parser("reset-password", help="set a new password and close the admin's sessions")
    r.add_argument("name")
    r.add_argument("--generate", action="store_true")
    d = asub.add_parser("delete", help="delete an admin")
    d.add_argument("name")
    d.add_argument("--yes", action="store_true", help="skip the typed confirmation")
    return p


ADMIN_COMMANDS = {
    "create": admin_create,
    "list": admin_list,
    "reset-password": admin_reset,
    "delete": admin_delete,
}


async def run_admin(settings: Settings, args) -> int:
    store, close = await open_store(settings)
    try:
        return await ADMIN_COMMANDS[args.admin_command](store, args)
    finally:
        await close()


async def run_migrate(settings: Settings) -> int:
    _, close = await open_store(settings)
    await close()
    print("Database is up to date.")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("psycopg.pool").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)     # one line per Docker API call otherwise
    args = build_parser().parse_args(argv)
    try:
        if args.command == "web":
            settings = load_settings(args.settings, port=args.port, base_path=args.base_path)
            return run_web(settings)
        if args.command == "health" and args.dispatcher:
            return run_dispatcher_health()
        settings = load_settings(args.settings)
        if args.command == "health":
            return run_health(settings)
        if args.command == "dispatcher":
            return run_dispatcher(settings)
        if args.command == "migrate":
            return asyncio.run(run_migrate(settings))
        if args.command == "project":
            return asyncio.run(run_project(settings, args))
        return asyncio.run(run_admin(settings, args))
    except (CliError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
