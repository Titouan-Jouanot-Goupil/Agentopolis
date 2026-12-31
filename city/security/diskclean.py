"""What the city deletes from Docker to stay small, in one place: the patch run cleans after
itself with it, and the tester's watchdog when the disk is filling up."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Callable

CACHED = ("city-worker-", "city-scanner-")      # built images no service runs


def _created(img: dict) -> float:
    created = img.get("Created") or 0
    if isinstance(created, str):
        try:
            return datetime.fromisoformat(created.rstrip("Z")).replace(tzinfo=UTC).timestamp()
        except ValueError:
            return 0
    return created


async def _tagged(docker) -> dict[str, dict]:
    return {tag: img for img in await docker.images() for tag in img.get("RepoTags") or []}


async def _remove(docker, name: str, why: str, log: Callable[[str], None]) -> None:
    try:
        if await docker.image_remove(name):
            log(f"{name}: removed ({why})")
    except Exception as exc:  # noqa: BLE001 - a cleanup never fails what called it
        log(f"{name}: could not remove: {exc}")


async def prune_previous(docker, log: Callable[[str], None], days: int = 0) -> None:
    """Remove the :previous of worker and scanner images once a newer :latest exists. Services
    keep theirs for the rollback; an image a running container uses stays."""
    try:
        tagged = await _tagged(docker)
    except Exception as exc:  # noqa: BLE001
        log(f"could not list the images: {exc}")
        return
    try:
        running = {(c.get("ImageID") or c.get("Image") or "").split(":")[-1]
                   for c in await docker.list("city.managed", all_=False)}
    except Exception as exc:  # noqa: BLE001 - unknown: remove nothing that might be in use
        log(f"could not list the running containers, :previous images stay: {exc}")
        return
    cutoff = time.time() - days * 86400
    for name, img in tagged.items():
        base = name.removesuffix(":previous")
        latest = tagged.get(f"{base}:latest")
        if base == name or not base.startswith(CACHED) or latest is None or latest["Id"] == img["Id"] \
                or _created(img) > cutoff:
            continue
        if img["Id"].split(":")[-1] in running:
            log(f"{name}: in use by a running container, keeping")
            continue
        await _remove(docker, name, "a newer :latest passed its checks", log)


async def remove_candidates(docker, log: Callable[[str], None]) -> None:
    """Remove the city's :candidate images: what a refused, failed, skipped or interrupted build
    leaves behind. Never while a patch run is building or rolling out."""
    try:
        names = [n for n in await _tagged(docker) if n.startswith("city-") and n.endswith(":candidate")]
    except Exception as exc:  # noqa: BLE001
        log(f"could not list the images: {exc}")
        return
    for name in names:
        await _remove(docker, name, "left by a build that was not rolled out", log)
