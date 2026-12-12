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
