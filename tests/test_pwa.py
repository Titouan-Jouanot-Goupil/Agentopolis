import json
from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / "city" / "web" / "static"


def test_manifest_and_icons():
    manifest = json.loads((STATIC / "manifest.webmanifest").read_text())
    assert manifest["start_url"] == "/city/"
    assert manifest["scope"] == "/city/"
    for icon in manifest["icons"]:
        assert (STATIC / Path(icon["src"]).name).is_file()
    assert {icon["sizes"] for icon in manifest["icons"]} >= {"192x192", "512x512"}


def test_service_worker_is_public(client):
    response = client.get("/city/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["service-worker-allowed"] == "/city/"


def test_login_links_manifest(client):
    response = client.get("/city/")
    assert response.status_code == 200
    assert '<link rel="manifest" href="/city/static/manifest.webmanifest">' in response.text

