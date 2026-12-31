"""Workers: cards with state and cost badge; add, edit, test, log in, enable,
disable and remove. Every change is a worker file in /srv/city/workers, written
here and reloaded by the dispatcher within seconds (at once, through NOTIFY).
Test, login and logout are tasks the dispatcher runs in short-lived containers."""

from __future__ import annotations

import hashlib
import re
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.adapters.common import strip_ansi
from city.web.pages import admin, checked_form, go, render, signed_in
from city.workers.capabilities import recommendation
from city.workers.files import (ADAPTER_SPECS, CAPABILITIES, CODEX_SANDBOXES, COST_CLASSES, NETWORKS, RESETS, SLUG_RE,
                                WORKER_REBUILD_KEY, file_status, image_repo_name, load_worker_text, read_worker_text,
                                remove_worker_file, render_worker_file, save_worker_file, set_capabilities, set_enabled,
                                worker_path)
from city.workers.login_steps import looks_signed_out, steps_for
from city.web.i18n import tr

router = APIRouter()

EDITABLE_CAPABILITIES = tuple(capability for capability in CAPABILITIES if capability != "drill")
RECOMMENDATION_LABELS = {
    "not_enough": "not enough data",
    "keep": "keep",
    "add": "add",
    "remove": "remove",
    "remove_too_slow": "remove (too slow)",
    "watch": "watch",
}

PREFILL_FIELDS = frozenset({"slug", "name", "adapter", "capabilities", "max_running", "enabled", "cost_class",
                            "save_for", "rank", "cost_note", "i_accept_charges", "monthly_cap_eur",
                            "model_name", "model_endpoint",
                            "model_edit_format", "network", "job_minutes", "codex_sandbox", "only_during", "reset"})

RESERVED = {"new", "cards", "preview"}        # /workers/<these> are pages, not workers

DEFAULTS = {
    "slug": "", "name": "", "adapter": "aider", "capabilities": ["cheap", "code"], "rank": 50, "save_for": [],
    "max_running": 1,
    "enabled": False, "cost_class": "free", "cost_note": "", "i_accept_charges": False, "monthly_cap_eur": None,
    "model_name": "ollama_chat/qwen2.5-coder:3b", "model_endpoint": "http://ollama:11434", "model_edit_format": "whole",
    "network": "", "job_minutes": 45, "codex_sandbox": "container", "only_during": "", "reset": "backoff",
}


def _records(request: Request):
    return request.app.state.records


def _dir(request: Request) -> str:
    return request.app.state.settings.workers_dir


def sha(text: str | None) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()


def load_proposals() -> list[dict]:
    """Load the hand-maintained worker suggestions shipped with the city."""
    path = Path(__file__).resolve().parents[2] / "workers" / "proposals.toml"
    with path.open("rb") as f:
        data = tomllib.load(f)
    proposals = data.get("proposal", [])
    if not isinstance(proposals, list):
        raise ValueError("proposals.toml must contain [[proposal]] entries")
    for proposal in proposals:
        required = ("name", "adapter", "model", "tier", "limits", "how_to_add", "source_url", "paid", "prefill")
        if any(key not in proposal for key in required) or any(
                not proposal[key] for key in required if key not in ("paid", "prefill")):
            raise ValueError("each proposal needs all documented fields")
        if proposal["adapter"] not in ADAPTER_SPECS:
            raise ValueError(f"unknown proposal adapter: {proposal['adapter']}")
        if not isinstance(proposal["paid"], bool) or not isinstance(proposal["prefill"], dict):
            raise ValueError("proposal paid must be boolean and prefill must be a table")
        if set(proposal["prefill"]) - PREFILL_FIELDS:
            raise ValueError("proposal prefill contains an unknown form field")
    return proposals


def new_worker_values(params) -> dict:
    """Apply only known form query parameters to the new worker defaults."""
    v = dict(DEFAULTS)
    for key in PREFILL_FIELDS:
        values = params.getlist(key)
        if not values:
            continue
        v[key] = values if key == "capabilities" else values[-1]
    v["capabilities"] = [c for c in (v["capabilities"] if isinstance(v["capabilities"], list)
                                      else str(v["capabilities"]).split(",")) if c in CAPABILITIES]
    v["save_for"] = [c for c in (v["save_for"] if isinstance(v["save_for"], list)
                                  else str(v["save_for"]).split(",")) if c in CAPABILITIES]
    if v["adapter"] not in ADAPTER_SPECS:
        v["adapter"] = DEFAULTS["adapter"]
    if v["cost_class"] not in COST_CLASSES:
        v["cost_class"] = DEFAULTS["cost_class"]
    if v["network"] not in NETWORKS + ("",):
        v["network"] = DEFAULTS["network"]
    v["only_during"] = "audit" if v["only_during"] == "audit" else ""
    if v["reset"] not in RESETS:
        v["reset"] = DEFAULTS["reset"]
    for key in ("rank", "max_running", "job_minutes"):
        try:
            v[key] = int(v[key])
        except (TypeError, ValueError):
            v[key] = DEFAULTS[key]
    v["enabled"] = v["enabled"] in (True, "yes")
    v["i_accept_charges"] = v["i_accept_charges"] in (True, "yes")
    if v["adapter"] == "codex" and not params.getlist("name"):
        v.update(capabilities=["code", "cheap"], model_name="", model_endpoint="", model_edit_format="",
                 job_minutes=60, cost_note="Free ChatGPT plan, Codex limits")
    return v


async def paid_state(request: Request) -> dict:
    settings = request.app.state.settings
    confirmation = await _records(request).paid_confirmation() if settings.allow_paid_workers else None
    return {"allowed": settings.allow_paid_workers, "confirmation": confirmation,
            "open": bool(settings.allow_paid_workers and confirmation)}


def values_from_form(form) -> tuple[dict, list[str]]:
    """The Add worker form's fields, trimmed and typed. Problems with the form
    itself; the file's own checks come from load_worker_text."""
    problems = []
    v = dict(DEFAULTS)
    v["slug"] = str(form.get("slug", "")).strip().lower()
    v["name"] = " ".join(str(form.get("name", "")).split())[:80]
    v["adapter"] = str(form.get("adapter", ""))
    v["capabilities"] = [c for c in form.getlist("capabilities") if c in CAPABILITIES]
    v["save_for"] = form.getlist("save_for")
    v["enabled"] = form.get("enabled") == "yes"
    v["cost_class"] = str(form.get("cost_class", ""))
    v["cost_note"] = " ".join(str(form.get("cost_note", "")).split())[:200]
    v["i_accept_charges"] = form.get("i_accept_charges") == "yes"
    for key in ("model_name", "model_endpoint", "model_edit_format"):
        v[key] = str(form.get(key, "")).strip()[:200]
    v["network"] = str(form.get("network", ""))
    v["only_during"] = "audit" if form.get("only_during") == "audit" else ""
    v["reset"] = str(form.get("reset", "backoff"))          # the file's own check refuses an unknown one
    v["codex_sandbox"] = str(form.get("codex_sandbox", "container"))
    for key, low, high, label in (("rank", 1, 100, "Rank"), ("max_running", 0, 8, "Jobs at once"),
                                  ("job_minutes", 1, 1440, "Time limit")):
        raw = str(form.get(key, "")).strip()
        try:
            v[key] = int(raw)
            if not low <= v[key] <= high:
                raise ValueError
        except ValueError:
            problems.append(tr("{label}: a whole number from {low} to {high}", label=label, low=low, high=high))
            v[key] = DEFAULTS[key]
    cap = str(form.get("monthly_cap_eur", "")).strip().replace(",", ".")
    if v["cost_class"] == "paid" and cap:
        try:
            v["monthly_cap_eur"] = float(cap)
            if not 0 < v["monthly_cap_eur"] <= 10_000:
                raise ValueError
        except ValueError:
            problems.append(tr("Monthly cap: a number of euros above 0"))
            v["monthly_cap_eur"] = None
    if not SLUG_RE.match(v["slug"]):
        problems.append(tr("File name: 1 to 40 lowercase letters, digits or '-', starting with a letter or digit"))
    elif v["slug"] in RESERVED:
        problems.append(tr("File name: {slug} is a page of the website, pick another", slug=v['slug']))
    if not v["name"]:
        problems.append(tr("Name: required"))
    if v["adapter"] not in ADAPTER_SPECS:
        problems.append(tr("Adapter: pick one of the built adapters"))
    if v["cost_class"] not in COST_CLASSES:
        problems.append(tr("Cost class: required"))
    if v["network"] not in NETWORKS and v["network"] != "":       # "" = the adapter's default
        problems.append(tr("Network: pick one"))
    if v["adapter"] != "aider":
        for key in ("model_endpoint", "model_edit_format"):
            v[key] = ""
    if v["adapter"] != "codex":
        v["codex_sandbox"] = ""
    elif v["codex_sandbox"] not in CODEX_SANDBOXES:
        problems.append(tr("Codex sandbox: pick one"))
    return v, problems


async def check_values(request: Request, form) -> dict:
    """Everything the preview and the save need: values, file text, problems, badge, status."""
    v, problems = values_from_form(form)
    text = render_worker_file(v)
    wf = load_worker_text(v["slug"] if SLUG_RE.match(v["slug"]) else "x", text)
    problems += [e for e in wf.errors if not e.startswith("file name")]
    if v["cost_class"] == "paid":
        if not v["i_accept_charges"]:
            problems.append(tr("Paid: tick that you accept charges (second lock)"))
        if v["monthly_cap_eur"] is None:
            problems.append(tr("Paid: set a monthly cap in euros (third lock)"))
    paid = await paid_state(request)
    status, reason = file_status(wf, paid["allowed"], bool(paid["confirmation"]))
    # "state", not "status": render() has its own status parameter (the HTTP code).
    return {"values": v, "text": text, "problems": list(dict.fromkeys(problems)), "state": status,
            "reason": reason, "w": {"cost_class": wf.cost_class}}


async def _rebuild_states(records, workers_rows: list[dict]) -> dict[str, dict]:
    """Latest auto-rebuild status per worker image tag (checked against security_tasks)."""
    state = await records.state_get(WORKER_REBUILD_KEY) or {}
    images = state.get("images") or {}
    if not images:
        return {}
    resolved: dict[str, dict] = {}
    out: dict[str, dict] = {}
    for w in workers_rows:
        tag = w.get("image") or ""
        name = image_repo_name(tag)
        entry = images.get(name)
        if not isinstance(entry, dict):
            continue
        if name not in resolved:
            info = dict(entry)
            if info.get("status") == "requested" and info.get("task_id"):
                task = await records.stask_get(int(info["task_id"]))
                if task and task["status"] in ("failed", "cancelled"):
                    info["status"] = "failed"
                    info["error"] = task.get("error") or f"patch task #{task['id']} {task['status']}"
            resolved[name] = info
        out[tag] = resolved[name]
    return out


# ---------- pages ----------

@router.get("/workers", response_class=HTMLResponse)
async def workers(request: Request) -> Response:
    session = await signed_in(request)
    if getattr(session, "role", "admin") != "admin":            # members: names, states and wake-ups only
        return render(request, "workers_member.html", session,
                      workers=[w for w in await _records(request).workers_list()
                               if w.get("adapter") != "drill" and w["status"] != "removed"])
    tab = request.query_params.get("tab")
    proposals = [p for p in load_proposals()
                 if not p["paid"] or request.app.state.settings.allow_paid_workers] if tab == "proposals" else []
    records = _records(request)
    workers_rows = await records.workers_list()
    rebuilds = await _rebuild_states(records, workers_rows) if tab != "proposals" else {}
    return render(request, "workers.html", session, workers=workers_rows, rebuilds=rebuilds,
                  paid=await paid_state(request), error=request.query_params.get("error"),
                  note=request.query_params.get("note"), tab=tab, proposals=proposals,
                  proposal_url=lambda p: request.app.state.settings.base_path + "/workers/new?" + urlencode(p["prefill"], doseq=True))


@router.get("/workers/cards", response_class=HTMLResponse)
async def worker_cards(request: Request) -> Response:
    """The cards, polled every 3 s."""
    session = await admin(request)
    records = _records(request)
    workers_rows = await records.workers_list()
    return render(request, "partials/worker_cards.html", session, workers=workers_rows,
                  rebuilds=await _rebuild_states(records, workers_rows))


async def capability_page(request: Request, session, *, status: int = 200, error: str | None = None,
                          note: str | None = None, selected: dict[str, list[str]] | None = None,
                          apply_slug: str | None = None) -> Response:
    records = _records(request)
    history = {(row["worker_id"], row["capability"]): row
               for row in await records.worker_capability_records()}
    capability_medians = {capability: None for capability in EDITABLE_CAPABILITIES}
    for row in history.values():
        if row.get("capability_median_minutes") is not None:
            capability_medians[row["capability"]] = row["capability_median_minutes"]
    workers = [worker for worker in await records.workers_list(include_removed=False)
               if worker["adapter"] != "drill" and not worker["slug"].startswith("drill-")]
    rows = []
    for worker in workers:
        current = set(worker.get("capabilities") or [])
        checked = set(selected[worker["slug"]]) if selected and worker["slug"] in selected else current
        cells = []
        for capability in EDITABLE_CAPABILITIES:
            record = history.get((worker["id"], capability), {
                "runs": 0, "accepted": 0, "first_try": 0, "came_back": 0, "failed": 0, "average_attempts": None,
                "median_minutes": None, "timed_runs": 0, "capability_median_minutes": None,
                "workers_with_data": 0,
            })
            badge, slow = recommendation(
                record["runs"], record["accepted"], record["first_try"], record["failed"], capability in current,
                median_minutes=record["median_minutes"],
                capability_median_minutes=record["capability_median_minutes"],
                timed_runs=record["timed_runs"], workers_with_data=record["workers_with_data"],
                job_minutes=record.get("job_minutes", 60),
            )
            if apply_slug == worker["slug"]:
                if badge in ("keep", "add"):
                    checked.add(capability)
                elif badge in ("remove", "remove_too_slow"):
                    checked.discard(capability)
            cells.append({"name": capability, "checked": capability in checked, "record": record, "badge": badge,
                          "label": RECOMMENDATION_LABELS.get(badge), "slow": slow})
        rows.append({"worker": worker, "cells": cells})

    gaps_by_capability: dict[str, list[int]] = {}
    for gap in await records.worker_capability_gaps():
        if gap["capability"] in EDITABLE_CAPABILITIES:
            gaps_by_capability.setdefault(gap["capability"], []).append(gap["id"])
    gaps = [{"capability": capability, "job_ids": ids, "count": len(ids)}
            for capability, ids in gaps_by_capability.items()]
    return render(request, "worker_capabilities.html", session, status=status, error=error, note=note,
                  capabilities=EDITABLE_CAPABILITIES, capability_medians=capability_medians,
                  workers=rows, gaps=gaps)


@router.get("/workers/capabilities", response_class=HTMLResponse)
async def worker_capabilities(request: Request) -> Response:
    session = await admin(request)
    return await capability_page(request, session)


@router.post("/workers/capabilities/{slug}")
async def worker_capabilities_save(request: Request, slug: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    if not SLUG_RE.match(slug):
        return Response("Not found", status_code=404)
    worker = await _records(request).worker_by_slug(slug)
    if (worker is None or worker["status"] == "removed" or worker["adapter"] == "drill"
            or slug.startswith("drill-")):
        return Response("Not found", status_code=404)

    action = str(form.get("action", ""))
    if action == "apply":
        return await capability_page(request, session, note=tr("Recommendations applied. Save to write these changes."),
                                     apply_slug=slug)
    if action != "save":
        return Response("Unknown action.", status_code=400)

    submitted = form.getlist("capabilities")
    invalid = [str(capability) for capability in submitted if capability not in EDITABLE_CAPABILITIES]
    chosen = list(dict.fromkeys(str(capability) for capability in submitted if capability in EDITABLE_CAPABILITIES))
    selected = {slug: chosen}
    if invalid:
        return await capability_page(request, session, status=400,
                                     error=tr("Unknown capability: ") + ", ".join(invalid), selected=selected)
    if not chosen:
        return await capability_page(request, session, status=400,
                                     error=tr("A worker must have at least one capability."), selected=selected)

    text = read_worker_text(_dir(request), slug)
    if text is None:
        return await capability_page(request, session, status=404,
                                     error=tr("The worker file is missing or cannot be read."), selected=selected)
    try:
        updated = set_capabilities(text, chosen)
        worker_file = load_worker_text(slug, updated)
        if worker_file.errors:
            return await capability_page(request, session, status=400,
                                         error=tr("Not saved: ") + "; ".join(worker_file.errors), selected=selected)
        save_worker_file(_dir(request), slug, updated)
    except (OSError, ValueError) as exc:
        return await capability_page(request, session, status=500, error=tr("Cannot save capabilities: {exc}", exc=exc),
                                     selected=selected)
    await _records(request).notify("workers")
    return go(request, "/workers/capabilities?note=Capabilities%20saved.")


@router.get("/workers/new", response_class=HTMLResponse)
async def worker_new(request: Request) -> Response:
    session = await admin(request)
    v = new_worker_values(request.query_params)
    return render(request, "worker_new.html", session, v=v, adapters=ADAPTER_SPECS, capabilities=CAPABILITIES,
                  networks=NETWORKS, sandboxes=CODEX_SANDBOXES, problems=[], paid=await paid_state(request))


@router.post("/workers/preview", response_class=HTMLResponse)
async def worker_preview(request: Request) -> Response:
    """The file the form would write, its badge and the state it would get: before you save."""
    session = await admin(request)
    form = await checked_form(request, session)
    return render(request, "partials/worker_preview.html", session, **await check_values(request, form))


@router.post("/workers")
async def worker_create(request: Request) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    checked = await check_values(request, form)
    v = checked["values"]

    def again(problems: list[str], status: int = 400) -> Response:
        return render(request, "worker_new.html", session, status=status, v=v, adapters=ADAPTER_SPECS,
                      capabilities=CAPABILITIES, networks=NETWORKS, sandboxes=CODEX_SANDBOXES, problems=problems,
                      paid=checked_paid)

    checked_paid = await paid_state(request)
    if checked["problems"]:
        return again(checked["problems"])
    try:
        save_worker_file(_dir(request), v["slug"], checked["text"], create=True)
    except FileExistsError:
        return again([tr("A worker file named {slug}.toml already exists: pick another file name.", slug=v['slug'])], 409)
    except OSError as exc:
        return again([tr("Cannot write the file: {strerror}. Check that {request} is writable.", strerror=exc.strerror, request=_dir(request))], 500)
    await _records(request).notify("workers")
    return go(request, f"/workers/{v['slug']}?note={quote('Saved. The dispatcher reads it within seconds.')}")


# The sign-in link and one-time code in a running login's output, shown in a box.
# Only links to the sign-in sites the city knows become clickable.
SIGNIN_URL_RE = re.compile(r"https://auth\.openai\.com/[A-Za-z0-9._~/?=&%-]*")
# Copilot: "To authenticate, visit https://github.com/login/device and enter code BD8E-74A3"
# Claude Code (`claude setup-token`): a claude.ai link; the admin pastes the code back.
CLAUDE_URL_RE = re.compile(r"https://claude\.ai/oauth/authorize\?[A-Za-z0-9._~/?=&%+-]*")
# Grok: a cursor.com sign-in link to approve, no code.
GROK_LINK_RE = re.compile(r"https://cursor\.com/api/auth/login\?[A-Za-z0-9._~/?=&%+-]*")
# Kiro: "Code: TTMT-DSRC" then "Open this URL: https://view.awsapps.com/start/#/device?user_code=TTMT-DSRC"
AWS_DEVICE_RE = re.compile(r"(https://view\.awsapps\.com/start/#/device\?user_code=([A-Z0-9]{4}-[A-Z0-9]{4}))")
GITHUB_DEVICE_RE = re.compile(r"(https://github\.com/login/device)\b[^\n]*?code ([A-Z0-9]{4}-[A-Z0-9]{4})\b")
SIGNIN_CODE_RE = re.compile(r"one-time code[^\n]*\n\s*([A-Z0-9]{4,8}-[A-Z0-9]{4,8})\b")
SIGNIN_EXPIRES_RE = re.compile(r"expires in (\d{1,3} minutes?)")


# Antigravity: a Google sign-in link; the admin pastes the authorization code back.
GOOGLE_URL_RE = re.compile(r"https://accounts\.google\.com/o/oauth2/auth\?[A-Za-z0-9._~/?=&%+-]*")
# A pasted authorization code (4/0Ab...), or the whole antigravity.google callback URL.
SIGNIN_PASTE_RE = re.compile(r"^[A-Za-z0-9._~/?=&%:+#-]{8,2000}$")   # Claude's codes contain "#"


def signin_prompt(output: str | None) -> dict | None:
    text = strip_ansi(output or "")
    google = GOOGLE_URL_RE.search(text)
    if google and "Code received" not in text:
        return {"kind": "google", "url": google.group(0)}
    if (claude := CLAUDE_URL_RE.search(text)) and "Code received" not in text:
        return {"kind": "claude", "url": claude.group(0)}
    if link := GROK_LINK_RE.search(text):
        if "Signed in" not in text[link.end():] and "Logged in" not in text[link.end():]:
            return {"kind": "link", "url": link.group(0)}
        return None
    if aws := AWS_DEVICE_RE.search(text):
        if "Logged in" not in text[aws.end():]:
            return {"kind": "aws", "url": aws.group(1), "code": aws.group(2), "expires": None}
        return None
    if gh := GITHUB_DEVICE_RE.search(text):
        if "Signed in successfully" not in text:
            return {"kind": "github", "url": gh.group(1), "code": gh.group(2), "expires": None}
        return None
    url, code = SIGNIN_URL_RE.search(text), SIGNIN_CODE_RE.search(text)
    if not (url and code):
        return None
    expires = SIGNIN_EXPIRES_RE.search(text)
    return {"url": url.group(0), "code": code.group(1), "expires": expires.group(1) if expires else None}


async def _worker_ctx(request: Request, slug: str) -> dict | None:
    records = _records(request)
    row = await records.worker_by_slug(slug)
    text = read_worker_text(_dir(request), slug)
    if row is None and text is None:
        return None
    test = login = None
    if row:
        test = await records.wtask_latest(row["id"], ("test",))
        login = await records.wtask_latest(row["id"], ("login", "logout"))
    try:
        mtime = worker_path(_dir(request), slug).stat().st_mtime if text is not None else None
    except OSError:
        mtime = None
    # The file is newer than what the dispatcher last read: its state is about to change.
    waiting = text is not None and (row is None or row["status"] == "removed" or row["file_mtime"] != mtime)
    signin = None
    if login and login["kind"] == "login" and login["status"] == "running":
        signin = signin_prompt(login["output"])
    rebuild = (await _rebuild_states(records, [row])).get(row["image"]) if row else None
    relogin = None
    if row and (row["config"] or {}).get("login"):
        last_login = await records.wtask_last_done(row["id"], "login")
        last_test = await records.wtask_last_done(row["id"], "test")
        expired = looks_signed_out(test["error"] if test and test["status"] != "done" else None, row["last_error"])
        relogin = {"steps": steps_for(row["adapter"]), "expired": expired,
                   "last_login": last_login["finished_at"] if last_login else None,
                   "last_test": last_test["finished_at"] if last_test else None}
    billing = None
    if row and row["status"] != "removed":
        billing = await _billing_ctx(request, row, text)
    return {"slug": slug, "w": row, "text": text, "test": test, "login": login, "signin": signin, "relogin": relogin,
            "rebuild": rebuild, "spec": ADAPTER_SPECS.get(row["adapter"]) if row else None,
            "file_missing": text is None, "waiting": waiting, "billing": billing}


async def _billing_ctx(request: Request, row: dict, text: str | None) -> dict:
    """Token usage and billing facts for one worker's panel."""
    records = _records(request)
    now = request.app.state.clock().astimezone(UTC)
    since_30d = now - timedelta(days=30)
    since_7d = now - timedelta(days=7)
    since_24h = now - timedelta(hours=24)

    # last_quota_reset_at is None if the worker has never been woken from a quota stop.
    last_reset = row.get("last_quota_reset_at")
    if last_reset is not None and not isinstance(last_reset, datetime):
        try:
            last_reset = datetime.fromisoformat(str(last_reset).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            last_reset = None
    if last_reset is not None and last_reset.tzinfo is None:
        last_reset = last_reset.replace(tzinfo=UTC)

    token_sums = await records.worker_token_sums(
        row["id"], since_30d, since_7d, since_24h,
        last_reset.astimezone(UTC) if last_reset else None,
    )

    # Last quota stop time and when the quota resets (from the worker DB row)
    quota_stop_at = None
    resets_at = row.get("resets_at")
    if resets_at is not None and not isinstance(resets_at, datetime):
        try:
            resets_at = datetime.fromisoformat(str(resets_at).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            resets_at = None
    if resets_at is not None and resets_at.tzinfo is None:
        resets_at = resets_at.replace(tzinfo=UTC)

    # The last quota_hit event gives us the quota stop time.
    quota_hits = await records.quota_hits_history(row["id"])
    if quota_hits:
        last_hit = quota_hits[-1]
        quota_stop_at = last_hit.get("at")
        if quota_stop_at is not None and not isinstance(quota_stop_at, datetime):
            try:
                quota_stop_at = datetime.fromisoformat(str(quota_stop_at).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                quota_stop_at = None
        if quota_stop_at is not None and quota_stop_at.tzinfo is None:
            quota_stop_at = quota_stop_at.replace(tzinfo=UTC)

    # Weekly left for antigravity: from the latest Test result
    weekly_left = None
    if row.get("adapter") == "antigravity" and row.get("test_result"):
        weekly_left = row["test_result"].get("weekly_left")

    # equivalent_usd_per_million_tokens from the worker file
    equiv_usd = None
    if text is not None:
        try:
            import tomllib as _tomllib
            data = _tomllib.loads(text)
            cost_data = data.get("cost", {})
            if isinstance(cost_data, dict):
                val = cost_data.get("equivalent_usd_per_million_tokens")
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                    equiv_usd = float(val)
        except Exception:
            pass

    # Potential cost calculation
    tokens_30d = token_sums["tokens_30d"]
    potential_cost_30d = None
    if equiv_usd is not None and tokens_30d > 0:
        potential_cost_30d = (tokens_30d / 1_000_000) * equiv_usd

    return {
        "tokens_24h": token_sums["tokens_24h"],
        "tokens_7d": token_sums["tokens_7d"],
        "tokens_30d": tokens_30d,
        "tokens_since_reset": token_sums["tokens_since_reset"],
        "last_reset": last_reset,
        "quota_stop_at": quota_stop_at,
        "resets_at": resets_at if row.get("status") == "sleeping" else None,
        "weekly_left": weekly_left,
        "equiv_usd": equiv_usd,
        "potential_cost_30d": potential_cost_30d,
        "adapter": row.get("adapter", ""),
        "cost_class": row.get("cost_class", ""),
    }


@router.get("/workers/{slug}", response_class=HTMLResponse)
async def worker_page(request: Request, slug: str) -> Response:
    session = await admin(request)
    if not SLUG_RE.match(slug):
        return Response("Not found", status_code=404)
    ctx = await _worker_ctx(request, slug)
    if ctx is None:
        return Response("Not found", status_code=404)
    from city.web.citymap import chart

    rows = await request.app.state.records.live_minutes_for("worker", slug)
    return render(request, "worker.html", session, **ctx, paid=await paid_state(request),
                  error=request.query_params.get("error"), note=request.query_params.get("note"),
                  chart=chart(rows))


@router.get("/workers/{slug}/live", response_class=HTMLResponse)
async def worker_live(request: Request, slug: str) -> Response:
    """State, test and login blocks, polled every 2 s."""
    session = await admin(request)
    if not SLUG_RE.match(slug):
        return Response("Not found", status_code=404)
    ctx = await _worker_ctx(request, slug)
    if ctx is None:
        return Response("Not found", status_code=404)
    return render(request, "partials/worker_live.html", session, **ctx, paid=await paid_state(request))


@router.get("/workers/{slug}/edit", response_class=HTMLResponse)
async def worker_edit(request: Request, slug: str) -> Response:
    session = await admin(request)
    text = read_worker_text(_dir(request), slug) if SLUG_RE.match(slug) else None
    if text is None:
        return Response("Not found", status_code=404)
    return render(request, "worker_edit.html", session, slug=slug, text=text, sha=sha(text), problems=[])


@router.post("/workers/{slug}/edit")
async def worker_edit_save(request: Request, slug: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    if not SLUG_RE.match(slug):
        return Response("Not found", status_code=404)
    text = str(form.get("text", "")).replace("\r\n", "\n")
    current = read_worker_text(_dir(request), slug)
    problems = []
    if current is None:
        problems.append(tr("The file was removed meanwhile. Add the worker again."))
    elif sha(current) != str(form.get("sha", "")):
        problems.append(tr("The file changed since you opened it. Your text is below; reload the page to see the new file and redo your change."))
    else:
        wf = load_worker_text(slug, text)
        problems += [tr("Not saved: {e}", e=e) for e in wf.errors]
    if problems:
        return render(request, "worker_edit.html", session, status=400, slug=slug, text=text, sha=sha(current),
                      problems=problems)
    try:
        save_worker_file(_dir(request), slug, text)
    except OSError as exc:
        return render(request, "worker_edit.html", session, status=500, slug=slug, text=text, sha=sha(current),
                      problems=[f"Cannot write the file: {exc.strerror}"])
    await _records(request).notify("workers")
    return go(request, f"/workers/{slug}?note={quote('Saved. The dispatcher reloads it within seconds.')}")


@router.post("/workers/{slug}/{action}")
async def worker_action(request: Request, slug: str, action: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    if not SLUG_RE.match(slug):
        return Response("Not found", status_code=404)
    records = _records(request)
    here = f"/workers/{slug}"

    def back(message: str, key: str = "error", where: str = here) -> Response:
        return go(request, f"{where}?{key}={quote(message)}")

    if action in ("enable", "disable"):
        text = read_worker_text(_dir(request), slug)
        if text is None:
            return back(tr("The worker file is gone."))
        try:
            save_worker_file(_dir(request), slug, set_enabled(text, action == "enable"))
        except (ValueError, OSError) as exc:
            return back(tr("Not changed: {exc}", exc=exc))
        await records.notify("workers")
        message = (tr("Enabled: it takes jobs as soon as the dispatcher reloads its file.") if action == "enable" else
                   tr("Disabled: it takes no new job. A job it is running now finishes first."))
        return back(message, "note")

    if action == "remove":
        row = await records.worker_by_slug(slug)
        if not remove_worker_file(_dir(request), slug):
            return back(tr("The worker file was already gone."), where="/workers")
        await records.notify("workers")
        if row and (row["config"] or {}).get("login") and form.get("forget_login") == "yes":
            await records.wtask_create(row["id"], "logout", session.admin_name)
        return back(tr("Removed {slug}.toml. Its history stays in the database.", slug=slug), "note", "/workers")

    row = await records.worker_by_slug(slug)
    if row is None or row["status"] == "removed":
        return back(tr("The dispatcher has not read this file yet: try again in a few seconds."))
    if action in ("test", "login", "logout"):
        if action != "logout" and row["status"] == "locked":
            return back(tr("This worker is locked: ") + (row["last_error"] or tr("Paid")))
        if action != "test" and not (row["config"] or {}).get("login"):
            return back(tr("This worker needs no login."))
        await records.wtask_create(row["id"], action, session.admin_name)
        return go(request, here)
    if action == "signin-code":
        try:
            task_id = int(str(form.get("task", "")))
        except ValueError:
            return back(tr("Unknown task."))
        task = await records.wtask_get(task_id)
        if task is None or task["worker_id"] != row["id"] or task["kind"] != "login" or task["status"] != "running":
            return back(tr("That sign-in is no longer running: press Log in again."))
        code = str(form.get("code", "")).strip()
        if not SIGNIN_PASTE_RE.match(code):
            return back(tr("Paste the authorization code (or the whole address of the page Google sent you to)."))
        await records.state_set(f"signin_code:{task_id}", {"code": code})
        return back(tr("Code sent: the sign-in finishes in a few seconds."), "note")
    if action == "cancel":
        try:
            task_id = int(str(form.get("task", "")))
        except ValueError:
            return back(tr("Unknown task."))
        task = await records.wtask_get(task_id)
        if task is None or task["worker_id"] != row["id"]:
            return back(tr("Unknown task."))
        await records.wtask_cancel(task_id)
        return go(request, here)
    return Response("Not found", status_code=404)
