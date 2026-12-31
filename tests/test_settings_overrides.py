import re

import pytest

from city.config import EDITABLE, SETTING_HELP, ConfigError, Settings, apply_overrides


def test_setting_help_covers_editable_settings():
    assert set(SETTING_HELP) == set(EDITABLE)
    assert all(isinstance(value, str) and value.strip() for value in SETTING_HELP.values())


def test_editable_is_explicitly_safe():
    forbidden = re.compile(
        r"paid|api.?key|provider|base_path|public_url|credential|security_|tester_attack|secret|"
        r"city_update|issues_repo|git_hosts|expected_ports|login_|session_|tests_enabled|tester_",
        re.I,
    )
    assert EDITABLE
    assert all(not forbidden.search(key) for key in EDITABLE)


def test_overrides_apply_only_allowlisted_values():
    settings = apply_overrides(Settings(), [
        {"key": "max_running", "value": 8},
        {"key": "allow_paid_workers", "value": True},
        {"key": "not_a_setting", "value": "ignored"},
    ])
    assert settings.max_running == 8
    assert settings.allow_paid_workers is False
    assert not hasattr(settings, "not_a_setting")


@pytest.mark.parametrize("value", [True, "8", 8.0, None])
def test_override_rejects_wrong_types(value):
    with pytest.raises(ConfigError, match="invalid type"):
        apply_overrides(Settings(), [{"key": "max_running", "value": value}])


def test_override_revalidates_settings():
    with pytest.raises(ConfigError, match="invalid max_running"):
        apply_overrides(Settings(), [{"key": "max_running", "value": 33}])


def test_dispatcher_reload_applies_database_overrides_to_startup_settings(tmp_path):
    import asyncio

    from city.dispatcher.watchers import reload_settings

    path = tmp_path / "settings.toml"
    path.write_text("max_running = 3\njob_memory_mb = 1000\nallow_paid_workers = true\n")
    base = Settings(max_running=4, job_memory_mb=1200, allow_paid_workers=False)

    class Records:
        async def settings_overrides(self):
            return [{"key": "max_running", "value": 6}]

    loaded = asyncio.run(reload_settings(base, Records()))
    assert loaded.max_running == 6
    assert loaded.job_memory_mb == 1200
    assert loaded.allow_paid_workers is False
