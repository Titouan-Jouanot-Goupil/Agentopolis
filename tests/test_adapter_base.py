"""What the signed-in command lines' adapters share (city/adapters/cli_base.py)."""

import re
from pathlib import Path

from city.adapters import cli_base as base
from city.planner.__main__ import PAID_ENV as PLANNER_PAID_ENV

ADAPTERS = Path(base.__file__).parent


def test_the_planner_refuses_nothing_the_shared_table_forgets():
    """The planner's image does not hold the adapters, so it keeps its own list."""
    assert set(PLANNER_PAID_ENV) <= {*base.PAID_KEYS["claude"], *base.PAID_KEYS["codex"]}


def test_no_paid_variable_reaches_a_cli(monkeypatch):
    monkeypatch.setenv("COPILOT_PROVIDER_ANYTHING", "x")
    monkeypatch.setenv("GH_TOKEN", "x")
    monkeypatch.setenv("CITY_MODEL", "m")
    env = base.clean_env("copilot", HOME="/login")
    assert "COPILOT_PROVIDER_ANYTHING" not in env and "GH_TOKEN" not in env
    assert env["HOME"] == "/login" and env["CITY_MODEL"] == "m"
    assert base.paid_vars("codex", env) == [] and base.paid_vars("unknown", ["GH_TOKEN"]) == []


def test_one_place_for_the_shared_parts():
    for file in ADAPTERS.glob("*.py"):
        if file.name not in ("cli_base.py", "aider.py", "drill.py"):
            assert not re.search(r"^(def (home|model_args|prompt_args)\(|PAID_\w*(KEYS|ENV) =)", file.read_text(), re.M), file.name


def test_the_result_is_the_last_object_that_is_one():
    lines = ["working", '{"status": "OLD"}', "{", '  "status": "SUCCESS",', '  "usage": {', '    "n": 1', "  }", "}", "a warning"]
    assert base.json_result(lines, lambda d: "status" in d) == {"status": "SUCCESS", "usage": {"n": 1}}
    assert base.json_result(["{broken", "text"], lambda d: True) == {}


def test_a_long_prompt_goes_through_a_file(tmp_path):
    assert base.prompt_args("short", str(tmp_path)) == ["-p", "short"]
    args = base.prompt_args("x" * (base.MAX_ARG_PROMPT + 1), str(tmp_path))
    assert args[:2] == ["--add-dir", str(tmp_path)] and "city-prompt.md" in args[-1]
    assert (tmp_path / "city-prompt.md").stat().st_size == base.MAX_ARG_PROMPT + 1


def test_the_usage_command_completes_the_quota_message():
    assert base.with_usage({}, False, "T", "m") == {}
    assert base.with_usage({}, True, "T", "m") == {"quota": True, "resets_at": "T", "quota_message": "m"}
    seen = {"quota": True, "resets_at": None, "quota_message": "limit"}
    assert base.with_usage(dict(seen), False, "T", "m") == {**seen, "resets_at": "T"}
    assert base.with_usage({**seen, "resets_at": "own"}, False, "T", "m")["resets_at"] == "own"


def test_a_pasted_code_is_taken_once(tmp_path):
    path = tmp_path / "code"
    assert base.pasted_code(path) == ""
    path.write_text(" abc#d \n")
    assert base.pasted_code(path) == "abc#d" and not path.exists()
