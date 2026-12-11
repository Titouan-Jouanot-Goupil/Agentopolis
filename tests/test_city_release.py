import asyncio
from datetime import UTC, datetime, timedelta

import httpx

from city.security.releases import check_city_release


def run(repo, tag="v0.9.12", current="0.9.11", status=200):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={"tag_name": tag, "published_at": "2026-12-01T12:00:00Z"})

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await check_city_release(client, repo, current, datetime(2026, 12, 10, tzinfo=UTC),
                                            log=lambda *_: None)

    return asyncio.run(check()), calls


def test_newer_city_release_has_cooldown():
    result, calls = run("owner/project")
    published = datetime(2026, 12, 1, 12, tzinfo=UTC)
    assert result == {"name": "Agentopolis", "version": "0.9.12", "tag": "v0.9.12", "published_at": published,
                      "cooldown_ends": published + timedelta(days=7)}
    assert len(calls) == 1
    assert calls[0].url.path == "/repos/owner/project/releases/latest"


def test_equal_and_older_city_releases_are_ignored():
    assert run("owner/project", "v0.9.11")[0] is None
    assert run("owner/project", "v0.9.10")[0] is None


def test_empty_repo_does_not_request():
    result, calls = run("")
    assert result is None
    assert calls == []


def test_unparseable_tag_and_http_error_are_ignored():
    assert run("owner/project", "release-next")[0] is None
    assert run("owner/project", status=503)[0] is None
