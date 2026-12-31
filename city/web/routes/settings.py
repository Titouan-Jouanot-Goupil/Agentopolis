"""Settings: the values in settings.toml (read-only here: no container can write
that file), the paid-worker lock, and the saved git credentials of private
repositories (see city/projects/credentials.py): a token or a private key is
written once and never shown again.

The first lock of a paid worker needs both allow_paid_workers = true in
settings.toml AND PAID typed on this page. The dispatcher clears the typed
confirmation whenever it starts with allow_paid_workers = false.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from city.config import EDITABLE, SETTING_HELP, ConfigError, apply_overrides
from city.projects import credentials
from city.projects.credentials import CredentialError
from city.web.pages import admin, checked_form, go, render
from city.web.i18n import tr

router = APIRouter()

CONFIRM_WORD = "PAID"


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request) -> Response:
    session = await admin(request)
    settings = request.app.state.settings
    file_settings = request.app.state.base_settings
    overrides = await request.app.state.records.settings_overrides()
    override_map = {row["key"]: row["value"] for row in overrides if row["key"] in EDITABLE}
    editable = [{"key": key, "help": SETTING_HELP.get(key, ""),
                 "file": getattr(file_settings, key), "override": override_map.get(key),
                 "has_override": key in override_map, "value": getattr(settings, key),
                 "kind": type(getattr(file_settings, key)).__name__}
                for key in sorted(EDITABLE)]
    records = request.app.state.records
    workers = await records.workers_list(include_removed=False)
    spent = await records.spend_month()
    paid_workers = [{**w, "spent": spent.get(w["slug"], 0.0)} for w in workers if w["cost_class"] == "paid"]
    confirmation = await records.paid_confirmation() if settings.allow_paid_workers else None
    users = await records.credential_users()
    creds = [{**c, "projects": users.get(c["name"], [])} for c in credentials.list_all(settings.git_credentials_dir)]
    return render(request, "settings.html", session, s=settings, confirmation=confirmation,
                  paid_workers=paid_workers, error=request.query_params.get("error"),
                  note=request.query_params.get("note"), credentials=creds,
                  shown=request.query_params.get("key"), editable=editable)


@router.post("/settings/{action}")
async def settings_action(request: Request, action: str) -> Response:
    session = await admin(request)
    form = await checked_form(request, session)
    settings = request.app.state.settings
    records = request.app.state.records

    def back(message: str, key: str = "error", anchor: str = "") -> Response:
        return go(request, f"/settings?{key}={quote(message)}{anchor}")

    root = settings.git_credentials_dir
    if action in ("setting-save", "setting-reset"):
        key = str(form.get("key", ""))
        if key not in EDITABLE:
            return Response("Forbidden setting", status_code=400)
        if action == "setting-reset":
            await records.settings_override_delete(key)
            updated = apply_overrides(request.app.state.base_settings, await records.settings_overrides())
            request.app.state.settings = updated
            return back(tr("{key} reset to its settings.toml value.", key=key), "note", "#editable-settings")
        raw = str(form.get("value", ""))
        base_settings = request.app.state.base_settings
        current = getattr(base_settings, key)
        try:
            if isinstance(current, bool):
                if raw.casefold() not in ("true", "false"):
                    raise ValueError("choose true or false")
                value = raw.casefold() == "true"
            elif isinstance(current, int):
                value = int(raw)
            else:
                value = raw
            updated = apply_overrides(base_settings, [{"key": key, "value": value}])
        except (ValueError, ConfigError) as exc:
            return back(str(exc), anchor="#editable-settings")
        await records.settings_override_set(key, getattr(updated, key))
        request.app.state.settings = apply_overrides(base_settings, await records.settings_overrides())
        return back(tr("{key} saved and applied.", key=key), "note", "#editable-settings")
    if action in ("git-key", "git-token", "git-delete"):
        try:
            if action == "git-key":
                c = credentials.create_key(root, str(form.get("name", "")), by=session.admin_name)
                return go(request, f"/settings?key={quote(c['name'])}&note="
                          + quote(f"Deploy key {c['name']} created: add its public key below to the repository,"
                                  " then clone with the SSH URL.") + "#git")
            if action == "git-token":
                c = credentials.save_token(root, str(form.get("name", "")), str(form.get("host", "")),
                                           str(form.get("username", "")), str(form.get("token", "")),
                                           settings.git_hosts, by=session.admin_name)
                return back(tr("Token {name} saved for {host}. It is not shown again.", name=c['name'], host=c['host']), "note", "#git")
            name = credentials.check_name(str(form.get("name", "")))
            used = (await records.credential_users()).get(name)
            if used:
                return back(tr("{name} is used by {used}: pick another credential there first.", name=name, used=', '.join(used)),
                            anchor="#git")
            credentials.delete(root, name)
            return back(tr("{name} deleted. Remove it on the git host too (its deploy keys or tokens).", name=name), "note", "#git")
        except CredentialError as exc:
            return back(str(exc), anchor="#git")

    if action == "paid-unlock":
        if not settings.allow_paid_workers:
            return back(tr("allow_paid_workers is false in /srv/city/settings.toml: Paid workers stay locked."))
        if str(form.get("confirm", "")).strip() != CONFIRM_WORD:
            return back(tr("Not unlocked: type {CONFIRM_WORD} in capitals to confirm.", CONFIRM_WORD=CONFIRM_WORD))
        await records.paid_confirm(session.admin_name)
        return back(tr("Paid workers unlocked. Each one still needs i_accept_charges = true and a monthly cap in its own file."), "note")
    if action == "paid-lock":
        await records.paid_lock()
        return back(tr("Paid workers locked again."), "note")
    return Response("Not found", status_code=404)
