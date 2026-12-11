import re

import pytest

from city.config import EDITABLE, ConfigError, Settings, apply_overrides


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
