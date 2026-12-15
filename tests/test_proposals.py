from __future__ import annotations

import tomllib
from pathlib import Path

from city.web.routes.workers import ADAPTER_SPECS, PREFILL_FIELDS, load_proposals, new_worker_values
from city.workers.files import CAPABILITIES


def test_proposals_toml_loads_and_validates():
    path = Path(__file__).parents[1] / "city" / "workers" / "proposals.toml"
    with path.open("rb") as f:
        raw = tomllib.load(f)
    proposals = load_proposals()
    assert proposals == raw["proposal"]
    assert proposals
    assert all(p["source_url"].startswith("https://") for p in proposals)
    assert all(p["adapter"] in ADAPTER_SPECS for p in proposals)
    assert all(not set(p["prefill"]) - PREFILL_FIELDS for p in proposals)


def test_paid_proposals_hidden_when_paid_workers_are_disabled(store, settings, monkeypatch):
    from tests.test_web import add_admin, login
    import city.web.routes.workers as workers_route
    from fastapi.testclient import TestClient
    from city.web.app import create_app
    from tests.conftest import SESSION_KEY

    class Records:
        async def workers_list(self):
            return []

    settings.allow_paid_workers = False
    paid = {"name": "Paid fixture", "adapter": "aider", "model": "model", "tier": "paid",
            "limits": "see source", "how_to_add": "see source", "source_url": "https://example.test/",
            "paid": True, "prefill": {"adapter": "aider"}}
    monkeypatch.setattr(workers_route, "load_proposals", lambda: [paid])
    app = create_app(settings, store, SESSION_KEY, records=Records())
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as test_client:
        add_admin(store)
        login(test_client)
        response = test_client.get("/city/workers?tab=proposals")
    assert response.status_code == 200
    assert paid["name"] not in response.text


def test_new_worker_query_prefill_uses_only_known_fields():
    class Params:
        def getlist(self, key):
            return {"adapter": ["aider"], "name": ["Suggested"], "capabilities": ["code", "unknown"],
                    "surprise": ["ignored"], "job_minutes": ["55"]}.get(key, [])

    values = new_worker_values(Params())
    assert values["adapter"] == "aider"
    assert values["name"] == "Suggested"
    assert values["capabilities"] == ["code"]
    assert values["job_minutes"] == 55
    assert "surprise" not in values
    assert set(CAPABILITIES) >= set(values["capabilities"])


def test_every_supported_login_adapter_has_a_proposal_that_prefills_a_valid_file():
    from city.workers.files import load_worker_text, render_worker_file

    proposals = load_proposals()
    adapters = {p["adapter"] for p in proposals}
    for name, spec in ADAPTER_SPECS.items():
        if spec.login:
            assert name in adapters, f"no proposal for the {name} worker"

    class Params:
        def __init__(self, prefill):
            self.prefill = prefill

        def getlist(self, key):
            value = self.prefill.get(key)
            if value is None:
                return []
            return [str(v) for v in value] if isinstance(value, list) else [str(value)]

    for p in proposals:
        if not ADAPTER_SPECS[p["adapter"]].login:
            continue                     # Aider's proposal leaves the model for the admin to choose
        values = new_worker_values(Params(p["prefill"]))
        text = render_worker_file(values)
        wf = load_worker_text(values["slug"] or "x", text, "x.toml")
        assert not wf.errors, (p["name"], wf.errors)
