"""Focused tests for ttyd reconnects after its container restarts."""

import asyncio
from types import SimpleNamespace

from city.web.routes import planner


def test_ttyd_page_headers_disable_caching():
    request = SimpleNamespace(headers={}, url=SimpleNamespace(scheme="https"))
    assert planner.tty_headers(request)["cache-control"] == "no-store"


def test_browser_gets_only_a_subprotocol_accepted_by_ttyd():
    ws = SimpleNamespace(scope={"subprotocols": ["other", "tty"]})
    assert planner.browser_subprotocol(ws, SimpleNamespace(subprotocol="tty")) == "tty"
    assert planner.browser_subprotocol(ws, SimpleNamespace(subprotocol=None)) is None


def test_ttyd_connect_retries_until_fake_upstream_is_ready(monkeypatch):
    calls = []
    fake_upstream = object()

    async def fake_unix_connect(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) < 3:
            raise OSError("socket is not ready")
        return fake_upstream

    monkeypatch.setattr("websockets.asyncio.client.unix_connect", fake_unix_connect)
    assert asyncio.run(planner.connect_ttyd("/tmp/fake-ttyd.sock")) is fake_upstream
    assert len(calls) == 3
    assert calls[-1][1]["subprotocols"] == ["tty"]


def test_ttyd_connect_stops_after_bounded_retry(monkeypatch):
    calls = []

    async def fake_unix_connect(*args, **kwargs):
        calls.append(1)
        raise OSError("no socket")

    monkeypatch.setattr("websockets.asyncio.client.unix_connect", fake_unix_connect)
    monkeypatch.setattr(planner, "TTY_CONNECT_RETRY_SECONDS", 0.3)
    try:
        asyncio.run(planner.connect_ttyd("/tmp/fake-ttyd.sock"))
    except OSError as exc:
        assert str(exc) == "no socket"
    else:
        raise AssertionError("connection unexpectedly succeeded")
    assert len(calls) > 1
