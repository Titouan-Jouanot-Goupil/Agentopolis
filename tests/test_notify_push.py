import asyncio
import json
import sys
from types import SimpleNamespace

from city import notify_push


class Records:
    def __init__(self):
        self.subs = [{"endpoint": str(i), "p256dh": "p", "auth": "a"} for i in range(3)]
        self.deleted = []
        self.state = {}

    async def push_subscriptions(self):
        return list(self.subs)

    async def push_subscription_delete(self, endpoint):
        self.deleted.append(endpoint)

    async def state_get(self, key):
        return self.state.get(key)

    async def state_set(self, key, value):
        self.state[key] = value


def test_send_all_sends_drops_expired_and_swallows(monkeypatch):
    records = Records()
    sent = []

    def fake_webpush(*, subscription_info, data, vapid_private_key, vapid_claims, timeout):
        assert subscription_info == {
            "endpoint": str(len(sent)),
            "keys": {"p256dh": "p", "auth": "a"},
        }
        assert json.loads(data) == {"title": "title", "body": "body", "url": "/city/security"}
        assert vapid_private_key == records.state["webpush_vapid"]["private"]
        assert vapid_claims == {"sub": "mailto:admin@localhost"}
        assert timeout == 10
        endpoint = subscription_info["endpoint"]
        sent.append(endpoint)
        if endpoint == "1":
            class Expired(Exception):
                response = type("Response", (), {"status_code": 410})()
            raise Expired()
        if endpoint == "2":
            raise RuntimeError("network down")

    monkeypatch.setitem(sys.modules, "pywebpush", SimpleNamespace(webpush=fake_webpush))
    asyncio.run(notify_push.send_all(records, "title", "body", "/city/security"))
    assert sent == ["0", "1", "2"]
    assert records.deleted == ["1"]
    assert records.state["webpush_vapid"]["public"]


def test_quota_recovery_survives_push_failure(monkeypatch):
    from city.dispatcher.service import Dispatcher

    class QuotaRecords:
        def __init__(self):
            self.slept = False
            self.handed_off = False

        async def worker_get(self, _worker_id):
            return {"quota_hits": 0}

        async def worker_sleep(self, *_args):
            self.slept = True

        async def job_handoff(self, *_args, **_kwargs):
            self.handed_off = True
            return "ready"

        async def event(self, *_args):
            pass

        async def usage_window_jobs(self, *_args, **_kwargs):
            return []

        async def state_get(self, _key):
            return None

        async def state_set(self, *_args):
            pass

    async def broken_push(*_args, **_kwargs):
        raise RuntimeError("push service unavailable")

    monkeypatch.setattr(notify_push, "push_all", broken_push)
    records = QuotaRecords()
    dispatcher = Dispatcher.__new__(Dispatcher)
    dispatcher.records = records
    worker = {"id": 4, "slug": "worker-a", "config": {"quota": {}, "limits": {}}}
    asyncio.run(dispatcher.quota_hit(8, worker, {}, "", None))
    assert records.slept and records.handed_off


def test_patch_incident_sends_security_notification(monkeypatch):
    from city.security import patch

    requested = []
    sent = []
    monkeypatch.setattr(patch.report, "request", lambda *args: requested.append(args))

    async def fake_push(records, title, body, url):
        sent.append((title, body, url))

    monkeypatch.setattr(notify_push, "push_all", fake_push)
    run = patch.PatchRun.__new__(patch.PatchRun)
    run.records = object()
    asyncio.run(run.incident("Patch failed"))
    assert requested == [("incident", "Patch failed", None)]
    assert sent == [("Security alert", "A patch run failed; see the Security page", "/city/security")]
