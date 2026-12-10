import pytest

from city.web.routes.projects import validate_idea_settings


@pytest.mark.parametrize("time", ["00:00", "09:00", "23:59"])
def test_idea_settings_accept_valid_time_and_focus(time):
    validate_idea_settings(time, "both")


@pytest.mark.parametrize("time", ["", "9:00", "24:00", "12:60", "12:00Z"])
def test_idea_settings_reject_invalid_time(time):
    with pytest.raises(ValueError, match="HH:MM"):
        validate_idea_settings(time, "new")


def test_idea_settings_reject_invalid_focus():
    with pytest.raises(ValueError, match="focus"):
        validate_idea_settings("09:00", "feature")
