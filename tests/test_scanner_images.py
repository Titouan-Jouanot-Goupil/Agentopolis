"""The scanner images (gigabytes, built for a test and removed after it) are not built again each
night: new findings are looked for in their saved list of packages (city/security/scan.py)."""

import asyncio
import os
import time

import pytest

from city.security import images, scan, trivy


@pytest.fixture
def city(tmp_path, monkeypatch):
    """seen: the builds, lists, scans and removals, in order; docker.there: is the image on the disk."""
    seen = []

    class Docker:
        there = False

        async def image_inspect(self, tag):
            return {"Id": "x"} if self.there else None

        async def image_remove(self, tag):
            seen.append("remove")

    class Compose:
        code = 0

        def __init__(self, *a):
            pass

        async def __call__(self, *args, **kw):
            seen.append("build")
            return Compose.code, "no space left"

    async def save(tag, path):
        path.parent.mkdir(exist_ok=True)
        path.write_text("{}")
        seen.append("list")

    async def read(path):
        seen.append("scan")
        return {"Results": []}
    monkeypatch.setattr(scan, "Compose", Compose)
    monkeypatch.setattr(scan, "SBOM_DIR", tmp_path / "sbom")
    monkeypatch.setattr(trivy, "save_sbom", save)
    monkeypatch.setattr(trivy, "scan_sbom", read)
    recipe = tmp_path / "Dockerfile"
    recipe.write_text("FROM a")
    img = images.CityImage("city-scanner-zap", [], "scanner-zap", recipe, profiles=["scanners"])
    docker = Docker()

    def look():
        seen.clear()
        assert asyncio.run(scan.image_report(docker, img)) == {"Results": []}
        return list(seen)
    look.docker, look.recipe, look.compose, look.seen, look.folder = docker, recipe, Compose, seen, tmp_path / "sbom"
    return look


def test_built_once_then_only_its_list_is_scanned(city):
    assert city() == ["build", "list", "remove", "scan"]
    assert city() == ["scan"] and city() == ["scan"]


def test_a_new_recipe_or_a_week_makes_the_list_again(city):
    city()
    city.recipe.write_text("FROM b")
    assert "build" in city() and len(list(city.folder.iterdir())) == 1          # the old list went
    old = time.time() - 8 * 86400
    os.utime(next(city.folder.iterdir()), (old, old))
    assert "build" in city()


def test_an_image_a_test_is_using_is_neither_built_nor_removed(city):
    city.docker.there = True
    assert city() == ["list", "scan"]


def test_a_failed_build_is_said_and_tried_again(city):
    city.compose.code = 1
    with pytest.raises(trivy.TrivyError, match="no space left"):
        city()
    city.compose.code = 0
    assert "build" in city()


def test_a_scan_unpacks_images_on_disk_and_clears_what_a_killed_scan_left(monkeypatch, tmp_path):
    monkeypatch.setattr(trivy, "TRIVY", "/bin/sh")
    monkeypatch.setattr(trivy, "CACHE", str(tmp_path / "cache"))
    left = tmp_path / "cache" / "tmp" / "trivy-old"
    left.mkdir(parents=True)
    (left / "layer").write_text("x")
    os.utime(left, (1, 1))
    recent = tmp_path / "cache" / "tmp" / "trivy-now"
    recent.mkdir()
    code, out, _ = asyncio.run(trivy._run(["-c", 'printf "%s" "$TMPDIR"'], 30))
    assert (code, out) == (0, str(tmp_path / "cache" / "tmp"))
    assert not left.exists() and recent.exists()
