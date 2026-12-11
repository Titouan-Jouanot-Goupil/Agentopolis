from fastapi.testclient import TestClient

from city.config import Settings
from city.web.app import create_app
from .conftest import SESSION_KEY


class RecordsMustNotBeRead:
    def __getattr__(self, name):
        raise AssertionError(f"guest accessed live records.{name}")


def test_guest_pages_are_public_and_contain_only_demo_data(store):
    app = create_app(Settings(), store, SESSION_KEY, records=RecordsMustNotBeRead())
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        for path in ("/city/guest", "/city/guest/readme", "/city/guest/help"):
            response = client.get(path)
            assert response.status_code == 200
            assert "/city/guest" in response.text
            assert "private-project-name" not in response.text
            assert "real-worker-name" not in response.text
        page = client.get("/city/guest")
        assert "demo-shop" in page.text
        assert "fox-1" in page.text and "turtle-1" in page.text
        assert "Add demo product search" in page.text
        assert 'hx-' not in page.text
        for path in ("/city/guest", "/city/guest/readme", "/city/guest/help"):
            assert client.post(path).status_code == 405


def test_guest_does_not_make_non_guest_links(store):
    app = create_app(Settings(), store, SESSION_KEY, records=RecordsMustNotBeRead())
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        for path in ("/city/guest", "/city/guest/readme", "/city/guest/help"):
            html = client.get(path).text
            assert 'href="/city/projects' not in html
            assert 'href="/city/jobs' not in html
            assert 'href="/city/workers' not in html
            assert 'href="/city/planner' not in html
            import re
            for href in re.findall(r'href="([^"]+)"', html):
                assert href.startswith("/city/guest") or href.startswith("/city/static/")


def test_protected_html_routes_still_require_login(store):
    app = create_app(Settings(), store, SESSION_KEY, records=RecordsMustNotBeRead())
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
    # Representative GETs cover every signed-in route family. Public health,
    # login and static assets are deliberately outside this list.
        for path in ("/city/", "/city/projects", "/city/jobs", "/city/workers", "/city/settings",
                     "/city/planner", "/city/status", "/city/usage", "/city/for-admins",
                     "/city/security", "/city/live", "/city/banner", "/city/workers/cards"):
            response = client.get(path)
            assert response.status_code == 303, (path, response.status_code)
