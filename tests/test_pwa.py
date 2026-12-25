import html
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
    assert '<button type="button" class="install-app" data-install-app aria-haspopup="dialog">Install app</button>' in response.text
    assert 'id="install-steps" class="help-pop" popover role="dialog"' in response.text
    text = html.unescape(response.text)       # the texts are escaped by the templates
    assert "tap the Share button, then tap 'Add to Home Screen'" in text
    assert "Open the menu (three dots), then choose 'Install' or 'Add to Home screen'." in text
    assert "Open the menu (three dots), then choose 'Install app' or 'Add to Home screen'." in text
    assert "Select the install icon in the address bar." in response.text


def test_install_button_is_in_signed_in_navigation(client, store):
    from .test_web import add_admin, login

    add_admin(store)
    assert login(client).status_code == 303
    response = client.get("/city/")
    assert '<button type="button" class="install-app" data-install-app aria-haspopup="dialog">Install app</button>' in response.text
    assert '<nav aria-label="Main">' in response.text
    assert '<footer class="install-app-mobile">' in response.text


def test_install_button_hides_when_installed_and_keeps_prompt_until_appinstalled():
    """Text only: nothing in the suite runs a browser."""
    source = (STATIC / "pwa.js").read_text()
    assert "window.matchMedia('(display-mode: standalone)')" in source
    assert "navigator.standalone === true" in source
    assert "window.addEventListener('appinstalled'" in source
    click_handler = source.split("document.addEventListener('click'", 1)[1]
    assert "await installPrompt.userChoice;" in click_handler
    assert "installPrompt = null" not in click_handler


def test_preview_link_opens_in_app_when_standalone():
    """Text only, as above."""
    source = (STATIC / "pwa.js").read_text()
    click_handler = source.split("document.addEventListener('click'", 1)[1]
    assert "a[data-preview-standalone]" in click_handler
    assert "previewLink && isInstalled()" in click_handler
    assert "previewLink.removeAttribute('target')" in click_handler
    assert "window.location.assign(previewLink.dataset.previewStandalone)" in click_handler

