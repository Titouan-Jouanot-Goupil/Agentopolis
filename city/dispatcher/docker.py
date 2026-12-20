"""A small async client for the Docker Engine API over the rootless socket,
and the hardened specs of the containers the dispatcher starts.

Every container the city starts is read-only, drops all capabilities, cannot
gain privileges, runs as a non-root user and has memory and process limits.
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass, field
from typing import Any

import httpx

API = "v1.44"   # oldest API version the city needs; newer daemons accept it
SLOW = 120.0    # seconds for creating or starting a container
USER = "10001:0"
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")


class DockerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Docker API {status}: {message}")
        self.status = status


class Docker:
    def __init__(self, socket_path: str = "/var/run/docker.sock", *, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
            base_url=f"http://docker/{API}",
            timeout=httpx.Timeout(30.0, read=None),
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _req(self, method: str, path: str, *, ok=(200, 201, 204), timeout: float | None = 30.0, **kw) -> httpx.Response:
        r = await self._client.request(method, path, timeout=timeout, **kw)
        if r.status_code not in ok:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            raise DockerError(r.status_code, str(msg)[:500])
        return r

    async def ping(self) -> bool:
        r = await self._client.get("/_ping", timeout=5)
        return r.status_code == 200

    async def image_exists(self, image: str) -> bool:
        return await self.image_id(image) is not None

    async def image_id(self, image: str) -> str | None:
        """The image's id (it changes with each build), or None when it is not there."""
        r = await self._req("GET", f"/images/{image}/json", ok=(200, 404))
        return str(r.json().get("Id") or image) if r.status_code == 200 else None

    async def create(self, name: str, spec: dict) -> str:
        # a busy daemon (a large image being unpacked, a disk usage count) can take
        # longer than the usual 30 s to create or start a container
        r = await self._req("POST", "/containers/create", params={"name": name}, json=spec, timeout=SLOW)
        return r.json()["Id"]

    async def start(self, cid: str) -> None:
        await self._req("POST", f"/containers/{cid}/start", ok=(204, 304), timeout=SLOW)

    async def wait(self, cid: str, timeout: float | None = None) -> int:
        r = await self._req("POST", f"/containers/{cid}/wait", timeout=timeout)
        return int(r.json().get("StatusCode", -1))

    async def inspect(self, cid: str) -> dict | None:
        r = await self._req("GET", f"/containers/{cid}/json", ok=(200, 404))
        return r.json() if r.status_code == 200 else None

    async def kill(self, cid: str) -> None:
        await self._req("POST", f"/containers/{cid}/kill", ok=(204, 404, 409))

    async def stop(self, cid: str, stop_timeout: int = 20) -> None:
        """Stop a container (SIGTERM, then SIGKILL after stop_timeout); a stopped one stays stopped."""
        await self._req("POST", f"/containers/{cid}/stop", params={"t": str(stop_timeout)},
                        ok=(204, 304, 404), timeout=stop_timeout + 90)

    async def restart(self, cid: str, stop_timeout: int = 10) -> None:
        await self._req("POST", f"/containers/{cid}/restart", params={"t": str(stop_timeout)},
                        timeout=stop_timeout + 90)

    async def network_connect(self, network: str, cid: str) -> None:
        """Put a created container on a second network (before it starts)."""
        await self._req("POST", f"/networks/{network}/connect", json={"Container": cid}, ok=(200,))

    async def network_disconnect(self, network: str, cid: str) -> None:
        """Cut a container off a network (the tester's drill: a worker loses its network)."""
        await self._req("POST", f"/networks/{network}/disconnect", json={"Container": cid, "Force": True},
                        ok=(200, 404))

    async def remove(self, cid: str) -> None:
        await self._req("DELETE", f"/containers/{cid}", params={"force": "true", "v": "true"}, ok=(204, 404, 409))

    async def logs(self, cid: str, tail: int | str = "all") -> tuple[str, str]:
        """(stdout, stderr) of a container started without a TTY."""
        r = await self._req("GET", f"/containers/{cid}/logs",
                            params={"stdout": "true", "stderr": "true", "tail": str(tail)})
        return demux(r.content)

    async def list(self, label: str, all_: bool = True) -> list[dict]:
        r = await self._req("GET", "/containers/json",
                            params={"all": "true" if all_ else "false", "filters": json.dumps({"label": [label]})})
        return r.json()

    async def running(self) -> list[dict]:
        """Every running container of this (rootless, city-only) daemon."""
        r = await self._req("GET", "/containers/json")
        return r.json()

    async def stats(self, cid: str) -> dict:
        """One reading of a container's counters (no wait for a second sample)."""
        r = await self._req("GET", f"/containers/{cid}/stats", params={"stream": "false", "one-shot": "true"},
                            timeout=20)
        return r.json()

    async def disk_usage(self) -> dict:
        """GET /system/df: images, containers, volumes and build cache sizes."""
        r = await self._req("GET", "/system/df", timeout=180)
        return r.json()

    async def network_exists(self, name: str) -> bool:
        r = await self._req("GET", f"/networks/{name}", ok=(200, 404))
        return r.status_code == 200

    async def volume_create(self, name: str, labels: dict[str, str]) -> None:
        """Create a named volume; an existing one is kept as it is."""
        if not NAME_RE.match(name):
            raise DockerError(400, f"invalid volume name {name!r}")
        await self._req("POST", "/volumes/create", json={"Name": name, "Labels": labels})

    async def volume_remove(self, name: str) -> bool:
        """True if removed, False if there was none. A volume in use raises (409)."""
        if not NAME_RE.match(name):
            raise DockerError(400, f"invalid volume name {name!r}")
        r = await self._req("DELETE", f"/volumes/{name}", ok=(204, 404))
        return r.status_code == 204

    # ---------- images (the security service) ----------

    async def images(self) -> list[dict]:
        """All local images (GET /images/json)."""
        r = await self._req("GET", "/images/json", timeout=60)
        return r.json()

    async def image_inspect(self, ref: str) -> dict | None:
        r = await self._req("GET", f"/images/{ref}/json", ok=(200, 404))
        return r.json() if r.status_code == 200 else None

    async def image_tag(self, source: str, target: str) -> None:
        """Point target ("repo:tag") at the image source (a name or an id)."""
        repo, _, tag = target.rpartition(":")
        if not repo or "/" in tag:
            raise DockerError(400, f"invalid target {target!r}")
        await self._req("POST", f"/images/{source}/tag", params={"repo": repo, "tag": tag}, ok=(200, 201))

    async def image_remove(self, ref: str) -> bool:
        """Untag (or delete) an image; an image a container uses is only untagged."""
        r = await self._req("DELETE", f"/images/{ref}", params={"noprune": "false"}, ok=(200, 404, 409))
        return r.status_code == 200

    async def registry_digest(self, ref: str) -> str:
        """The digest the registry serves for ref now, without pulling it."""
        r = await self._req("GET", f"/distribution/{ref}/json", timeout=60)
        return r.json()["Descriptor"]["digest"]

    async def pull(self, ref: str, timeout: float = 1800) -> None:
        name, _, tag = ref.rpartition(":") if ":" in ref.rsplit("/", 1)[-1] else (ref, "", "latest")
        async with self._client.stream("POST", "/images/create", params={"fromImage": name, "tag": tag},
                                       timeout=timeout) as r:
            if r.status_code != 200:
                raise DockerError(r.status_code, (await r.aread()).decode("utf-8", "replace")[:500])
            async for line in r.aiter_lines():
                if '"error"' in line:
                    try:
                        msg = json.loads(line).get("error")
                    except ValueError:
                        msg = line
                    if msg:
                        raise DockerError(500, f"pull {ref}: {msg}"[:500])

    # ---------- exec (the security service's database backups) ----------

    async def exec_run(self, cid: str, cmd: list[str], *, user: str = "", sink=None,
                       timeout: float = 3600) -> tuple[int, str, str]:
        """Run cmd in a running container. stdout goes to sink(bytes) when given (a
        large pg_dump), else it is returned; stderr is always returned (last 20 kB)."""
        r = await self._req("POST", f"/containers/{cid}/exec",
                            json={"Cmd": cmd, "AttachStdout": True, "AttachStderr": True, "User": user})
        eid = r.json()["Id"]
        out, err = bytearray(), bytearray()
        buf = bytearray()
        async with self._client.stream("POST", f"/exec/{eid}/start", json={"Detach": False, "Tty": False},
                                       timeout=timeout) as resp:
            if resp.status_code != 200:
                raise DockerError(resp.status_code, (await resp.aread()).decode("utf-8", "replace")[:500])
            async for chunk in resp.aiter_bytes():
                buf.extend(chunk)
                while len(buf) >= 8:
                    size = struct.unpack(">I", buf[4:8])[0]
                    if len(buf) < 8 + size:
                        break
                    stream, data = buf[0], bytes(buf[8:8 + size])
                    del buf[:8 + size]
                    if stream == 2:
                        err.extend(data)
                        del err[:-20000]
                    elif sink is not None:
                        sink(data)
                    else:
                        out.extend(data)
        info = (await self._req("GET", f"/exec/{eid}/json")).json()
        return int(info.get("ExitCode") if info.get("ExitCode") is not None else -1), \
            out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def service_containers(self, project: str, service: str, all_: bool = False) -> list[dict]:
        """The containers of one compose service (never a job or git container from its image)."""
        r = await self._req("GET", "/containers/json", params={
            "all": "true" if all_ else "false",
            "filters": json.dumps({"label": [f"com.docker.compose.project={project}",
                                             f"com.docker.compose.service={service}"]})})
        return [c for c in r.json() if service_of(c) == service]


def service_of(c: dict) -> str | None:
    """The compose service a container runs, or None. Images built by compose carry
    its project and service labels, and containers inherit their image's labels:
    a job, git, preview or scanner container started from such an image is no
    service. Only compose's own containers get a container number."""
    labels = c.get("Labels") or {}
    if (labels.get("com.docker.compose.oneoff") == "True" or "city.role" in labels
            or not labels.get("com.docker.compose.container-number")):
        return None
    return labels.get("com.docker.compose.service") or None


def demux(raw: bytes) -> tuple[str, str]:
    """Split Docker's multiplexed log stream: 8-byte headers (stream, 0, 0, 0, size)."""
    out, err = bytearray(), bytearray()
    i = 0
    while i + 8 <= len(raw) and raw[i] in (0, 1, 2) and raw[i + 1:i + 4] == b"\0\0\0":
        stream, size = raw[i], struct.unpack(">I", raw[i + 4:i + 8])[0]
        (err if stream == 2 else out).extend(raw[i + 8:i + 8 + size])
        i += 8 + size
    if i == 0:                  # not multiplexed (a TTY container): all stdout
        out.extend(raw)
    return out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# ---------- container specs ----------

@dataclass
class Mount:
    source: str          # a host path: the daemon reads it on the VM
    target: str
    read_only: bool = False

    def bind(self) -> str:
        return f"{self.source}:{self.target}:{'ro' if self.read_only else 'rw'}"


@dataclass
class RunSpec:
    image: str
    cmd: list[str] | None = None
    env: dict[str, str] = field(default_factory=dict)
    mounts: list[Mount] = field(default_factory=list)
    network: str = "none"             # a full network name, or "none"
    memory_mb: int = 512
    pids: int = 256
    tmpfs_mb: int = 256
    labels: dict[str, str] = field(default_factory=dict)
    workdir: str | None = None
    volumes: list[tuple[str, str]] = field(default_factory=list)   # (named volume, target)
    # More writable in-memory folders, path -> MB: the cache folders inside a
    # read-only node_modules (they must exist in it, as empty folders).
    tmpfs_extra: dict[str, int] = field(default_factory=dict)
    tmpfs_exec: bool = False          # /tmp allows exec (Claude Code runs helpers it unpacks there)
    entrypoint: list[str] | None = None  # replaces the image's ENTRYPOINT (worker images run city.adapters)

    def to_api(self) -> dict[str, Any]:
        mem = self.memory_mb * 1024 * 1024
        spec: dict[str, Any] = {
            "Image": self.image,
            "User": USER,
            "Env": [f"{k}={v}" for k, v in sorted(self.env.items())],
            "Labels": {"city.managed": "1", **self.labels},
            "AttachStdin": False, "Tty": False, "OpenStdin": False,
            **({"Entrypoint": self.entrypoint} if self.entrypoint is not None else {}),
            "HostConfig": {
                "Binds": [m.bind() for m in self.mounts],
                "NetworkMode": self.network,
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Memory": mem,
                "MemorySwap": mem,            # no swap: the cap is the cap
                "PidsLimit": self.pids,
                "Tmpfs": {"/tmp": f"rw,{'exec,' if self.tmpfs_exec else ''}nosuid,nodev,size={self.tmpfs_mb}m,mode=1777",
                          **{path: f"rw,nosuid,nodev,size={mb}m,mode=1777" for path, mb in self.tmpfs_extra.items()}},
                "Init": True,
                "Privileged": False,
                "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m", "max-file": "2"}},
                "RestartPolicy": {"Name": "no"},
            },
        }
        if self.volumes:
            spec["HostConfig"]["Mounts"] = [
                {"Type": "volume", "Source": name, "Target": target, "ReadOnly": False}
                for name, target in self.volumes
            ]
        if self.cmd is not None:
            spec["Cmd"] = self.cmd
        if self.workdir:
            spec["WorkingDir"] = self.workdir
        return spec
