from .conftest import needs_pg
from .test_phase4_pg import admin_session, city, ready_project  # noqa: F401  (fixture)


@needs_pg
def test_admin_notes_page_and_dispatcher_copy(city):
    response = city.get("/city/for-admins")
    assert response.status_code == 303
    admin_session(city)
    city.call(city.records.state_set, "admin_notes", {
        "section": '<script>alert(1)</script> https://example.com/path\n\n- First item with `code`\n  continued\n- Second',
        "mtime": None,
    })
    response = city.get("/city/for-admins")
    assert response.status_code == 200
    assert '<section class="panel admin-notes">' in response.text
    # A list: Jinja's block.items would be dict.items, not the key (the 0.9.16 crash).
    assert "<li>First item with <code>code</code> continued</li><li>Second</li>" in response.text
    assert '<a href="https://example.com/path"' in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert "<script>alert(1)</script>" not in response.text
    assert "For admins" in response.text

    from city.dispatcher.service import Dispatcher

    path = city.tmp / "projects"
    path.mkdir(exist_ok=True)
    (path / "CLAUDE.md").write_text("## For the admin\nPlease review.\n## Other\nignore")
    dispatcher = Dispatcher(city.settings, city.records, None)
    city.call(dispatcher.read_admin_notes)
    assert city.call(city.records.state_get, "admin_notes")["section"] == "Please review."


@needs_pg
def test_state_read_back_can_be_written_again(city):
    # The watchdog reads a state (state_get adds "at", a datetime) and writes it back.
    city.call(city.records.state_set, "watchdog_unhealthy", {"web": {"checks": 1}})
    value = city.call(city.records.state_get, "watchdog_unhealthy")
    value["web"]["checks"] = 2
    city.call(city.records.state_set, "watchdog_unhealthy", value)
    again = city.call(city.records.state_get, "watchdog_unhealthy")
    assert again["web"] == {"checks": 2}


@needs_pg
def test_state_keeps_its_own_at(city):
    # self_deploy stores "at" as an ISO string; the Security page slices it.
    city.call(city.records.state_set, "self_deploy", {"at": "2026-12-19T04:32:35+00:00", "result": "ok"})
    assert city.call(city.records.state_get, "self_deploy")["at"] == "2026-12-19T04:32:35+00:00"
    admin_session(city)
    city.call(city.records.state_set, "self_publish", {"at": "2026-12-20T09:02:41+00:00", "error": "refused"})
    page = city.get("/city/security")
    assert page.status_code == 200
