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
    assert ('<li>First item with <code class="copyable" data-copy="code" title="Click to copy" tabindex="0">code</code>'
            " continued</li><li>Second</li>") in response.text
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


@needs_pg
def test_full_stop_form(city, tmp_path, monkeypatch):
    """The City page's Full stop box: refusals, then one task."""
    from datetime import UTC, datetime, timedelta

    from city import fullstop

    monkeypatch.setattr(fullstop, "WAKE_DIR", tmp_path)
    csrf = admin_session(city)
    page = city.get("/city/").text
    assert 'id="full-stop"' in page and "wake timer is not running" in page
    later = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")

    def post(**form):
        return city.post("/city/full-stop", data={"csrf": csrf, **form}, follow_redirects=False)

    assert "full_stop_error" in post(wake_at=later, confirm="stop").headers["location"]
    soon = (datetime.now(UTC) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    assert "15+minutes" in post(wake_at=soon, confirm="STOP").headers["location"].replace("%20", "+")
    assert "NO-TIMER" in post(wake_at=later, confirm="STOP").headers["location"]
    (tmp_path / fullstop.HEARTBEAT_FILE).write_text("ok")          # the host timer runs
    assert post(wake_at=later, confirm="STOP").headers["location"].endswith("/#full-stop")
    tasks = [t for t in city.call(city.records.stasks_open) if t["kind"] == "full_stop"]
    assert len(tasks) == 1 and tasks[0]["options"]["wake_at"].startswith(later)
    assert "already on its way" in post(wake_at=later, confirm="STOP").headers["location"].replace("%20", " ")
    assert "A full stop is on its way" in city.get("/city/").text


@needs_pg
def test_for_admins_commands_can_be_copied(city):
    """Command blocks get a Copy button; the copy script is on the page."""
    admin_session(city)
    city.call(city.records.state_set, "admin_notes",
              {"section": "**Run this**\n1. Then:\n   ```\n   echo <hi>\n   ```\n", "mtime": None})
    page = city.get("/city/for-admins").text
    assert '<h2 class="admin-item">Run this</h2>' in page
    assert 'class="secondary copy-button" data-copy="echo &lt;hi&gt;"' in page
    assert "/static/copy.js" in page
