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


def test_secret_like_values_are_never_kept_or_shown():
    """The admin asked for it (#15): api keys, tokens and passwords alert, but only as "(hidden)"."""
    before, _ = settings_diff(None, b'openai_api_key = "sk-first-value"\ncity_token = "t1"\n', "first")
    assert before["sensitive_values"] == {"openai_api_key": "(hidden)", "city_token": "(hidden)"}
    assert "sk-first-value" not in str(before) and '"t1"' not in str(before)
    _, entry = settings_diff(before, b'openai_api_key = "sk-second-value"\ncity_token = "t1"\n', "next")
    assert entry["alert"] is True and entry["changed_keys"] == ["openai_api_key"]
    assert entry["values"] == {"openai_api_key": {"old": "(hidden)", "new": "(hidden)"}}
    assert "sk-" not in str(entry)
    _, entry = settings_diff(before, b'city_token = "t1"\n', "removed")
    assert entry["values"] == {"openai_api_key": {"old": "(hidden)", "new": None}}
    # A snapshot from before the masking still holds the raw value: it never reaches the entry.
    old = {**before, "sensitive_values": {"openai_api_key": "sk-raw-old"}}
    _, entry = settings_diff(old, b'openai_api_key = "sk-new"\n', "later")
    assert "sk-raw-old" not in str(entry) and "sk-new" not in str(entry)


def test_the_security_page_masks_old_entries_too():
    from city.web.routes.security import masked_changes
    old = [{"at": "x", "changed_keys": ["api_key", "allow_paid_workers"], "alert": True,
            "values": {"api_key": {"old": "sk-raw", "new": "sk-raw2"}, "allow_paid_workers": {"old": False, "new": True}}},
           {"at": "y", "changed_keys": ["port"], "alert": False}]
    shown = masked_changes(old)
    assert shown[0]["values"] == {"api_key": {"old": "(hidden)", "new": "(hidden)"},
                                  "allow_paid_workers": {"old": False, "new": True}}
    assert shown[1] == old[1] and "sk-raw" in str(old)       # the stored list is not changed in place
