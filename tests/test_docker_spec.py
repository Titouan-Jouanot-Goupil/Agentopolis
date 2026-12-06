import asyncio
import json
import struct

import httpx

from city.dispatcher.docker import Docker, Mount, RunSpec, demux


def frame(stream: int, data: bytes) -> bytes:
    return bytes([stream, 0, 0, 0]) + struct.pack(">I", len(data)) + data


def test_demux():
    raw = frame(1, b"out1\n") + frame(2, b"err\n") + frame(1, b"out2\n")
    assert demux(raw) == ("out1\nout2\n", "err\n")
    assert demux(b"plain tty output") == ("plain tty output", "")


def test_every_container_is_hardened():
    spec = RunSpec(image="city-worker-aider:latest", env={"A": "1"},
                   mounts=[Mount("/srv/city/projects/p/work/1", "/work"),
                           Mount("/srv/city/projects/p/logs/1", "/logs")],
                   network="city_models", memory_mb=1200, labels={"city.role": "job"}).to_api()
    hc = spec["HostConfig"]
    assert spec["User"] == "10001:0"
    assert hc["ReadonlyRootfs"] is True and hc["Privileged"] is False
    assert hc["CapDrop"] == ["ALL"] and hc["SecurityOpt"] == ["no-new-privileges:true"]
    assert hc["Memory"] == hc["MemorySwap"] == 1200 * 1024 * 1024
    assert hc["PidsLimit"] == 256 and hc["Init"] is True
    assert hc["NetworkMode"] == "city_models"
    assert hc["Binds"] == ["/srv/city/projects/p/work/1:/work:rw", "/srv/city/projects/p/logs/1:/logs:rw"]
    assert "docker.sock" not in json.dumps(spec)
    assert spec["Labels"]["city.managed"] == "1" and spec["Labels"]["city.role"] == "job"
    assert not any(e.startswith("ANTHROPIC_API_KEY") for e in spec["Env"])


def test_client_calls():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/containers/create"):
            body = json.loads(request.content)
            assert body["HostConfig"]["CapDrop"] == ["ALL"]
            return httpx.Response(201, json={"Id": "abc"})
        if request.url.path.endswith("/wait"):
            return httpx.Response(200, json={"StatusCode": 3})
        if request.url.path.endswith("/logs"):
            return httpx.Response(200, content=frame(1, b"hello\n"))
        if "/images/" in request.url.path:
            return httpx.Response(404, json={"message": "no such image"})
        return httpx.Response(204)

    async def body():
        d = Docker(transport=httpx.MockTransport(handler))
        cid = await d.create("city-job-1", RunSpec(image="x").to_api())
        await d.start(cid)
        assert await d.wait(cid) == 3
        assert await d.logs(cid) == ("hello\n", "")
        assert await d.image_exists("nope:latest") is False
        await d.remove(cid)
        await d.close()

    asyncio.run(body())
    assert seen[0][1] == "/v1.44/containers/create" and seen[0][2] == {"name": "city-job-1"}
    assert ("DELETE", "/v1.44/containers/abc", {"force": "true", "v": "true"}) in seen
