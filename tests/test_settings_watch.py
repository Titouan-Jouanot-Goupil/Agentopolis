from city.dispatcher.settings_watch import settings_diff


def test_initial_snapshot_has_no_change():
    snapshot, entry = settings_diff(None, b"max_running = 4\n", "now")
    assert entry is None
    assert snapshot["sha256"]
    assert snapshot["keys"].keys() == {"max_running"}
    assert "max_running" not in snapshot["sensitive_values"]


def test_unchanged_file_has_no_change():
    raw = b"max_running = 4\n"
    snapshot, _ = settings_diff(None, raw, "first")
    next_snapshot, entry = settings_diff(snapshot, raw, "next")
    assert entry is None
    assert next_snapshot == snapshot


def test_added_key_reports_name_without_value():
    before, _ = settings_diff(None, b"max_running = 4\n", "first")
    _, entry = settings_diff(before, b"max_running = 4\nport = 3032\n", "next")
    assert entry == {"at": "next", "changed_keys": ["port"], "alert": False}
    assert "3032" not in str(entry)


def test_ordinary_value_change_reports_name_without_values():
    before, _ = settings_diff(None, b"max_running = 4\n", "first")
    _, entry = settings_diff(before, b"max_running = 8\n", "next")
    assert entry["changed_keys"] == ["max_running"]
    assert entry["alert"] is False
    assert "4" not in str(entry) and "8" not in str(entry)


def test_paid_setting_change_is_alert_with_old_and_new_values():
    before, _ = settings_diff(None, b"allow_paid_workers = false\n", "first")
    _, entry = settings_diff(before, b"allow_paid_workers = true\n", "next")
    assert entry["changed_keys"] == ["allow_paid_workers"]
    assert entry["alert"] is True
    assert entry["values"] == {"allow_paid_workers": {"old": False, "new": True}}


def test_invalid_toml_is_alert():
    _, entry = settings_diff(None, b"port = [\n", "next")
    assert entry["alert"] is True
    assert entry["changed_keys"] == ["<parse error>"]
    assert "error" in entry
