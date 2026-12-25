from fastapi.testclient import TestClient
from fastapi.routing import APIRoute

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
            assert '<body class="guest-page">' in response.text
            assert "private-project-name" not in response.text
            assert "real-worker-name" not in response.text
        page = client.get("/city/guest")
        assert '<section class="panel guest-demo">' in page.text
        assert "demo-shop" in page.text
        assert "fox-1" in page.text and "turtle-1" in page.text
        assert "Add demo product search" in page.text
        assert 'hx-' not in page.text
        for path in ("/city/guest", "/city/guest/readme", "/city/guest/help"):
            assert client.post(path).status_code == 405
        assert '<pre class="readme">' in client.get("/city/guest/readme").text
        assert '<section class="panel">' in client.get("/city/guest/help").text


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
                assert href.startswith("/city/guest") or href.startswith("/city/static/") \
                    or href.startswith("/city/language/")


def test_protected_html_routes_still_require_login(store):
    app = create_app(Settings(), store, SESSION_KEY, records=RecordsMustNotBeRead())
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        # Inspect the actual outer and mounted application routes. Health,
        # login, static assets and the public guest pages are intentionally open.
        outer = app.app
        inner = outer.state.inner
        routes = list(outer.routes)
        routes.extend(route for route in inner.routes if isinstance(route, APIRoute))
        checked = set()
        for route in routes:
            if not isinstance(route, APIRoute) or "GET" not in route.methods:
                continue
            path = route.path
            if (path.startswith(("/guest", "/health", "/login", "/static"))
                    or path == "/sw.js" or path in ("/", "/city")):
                continue
            # Fill route parameters with harmless values so every GET endpoint
            # can be requested without knowing its backing resource.
            import re
            path = re.sub(r"\{[^}:]+:path\}", "sample", path)
            path = re.sub(r"\{[^}]+\}", "1", path)
            url = "/city" + path
            if url in checked:
                continue
            checked.add(url)
            response = client.get(url)
            assert response.status_code in (303, 401, 404), (url, response.status_code)
