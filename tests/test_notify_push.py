import asyncio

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


def test_push_all_sends_drops_expired_and_swallows(monkeypatch):
    records = Records()
    sent = []

    def fake_send(sub, payload, key):
        sent.append(sub["endpoint"])
        if sub["endpoint"] == "1":
            class Expired(Exception):
                response = type("Response", (), {"status_code": 410})()
            raise Expired()
        if sub["endpoint"] == "2":
            raise RuntimeError("network down")

    monkeypatch.setattr(notify_push, "_send", fake_send)
    asyncio.run(notify_push.push_all(records, "title", "body", "/city/security"))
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
