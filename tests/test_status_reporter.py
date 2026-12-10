"""Focused tests for status report size and retention limits."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest

if not (Path(__file__).parents[1] / "ops" / "status.py").is_file():   # the city-app image has no ops/
    pytest.skip("ops/ not present", allow_module_level=True)


@pytest.fixture
def status_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CITY_ROOT", str(tmp_path))
    path = Path(__file__).parents[1] / "ops" / "status.py"
    spec = importlib.util.spec_from_file_location("status_reporter_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    module.STATUS = tmp_path / "status"
    return module


def make_info(logs: dict[str, str]) -> dict:
    return {
        "at": datetime(2026, 12, 10, tzinfo=UTC),
        "version": "test", "docker_ok": True, "services": [], "docker_error": "",
        "web_ok": True, "web_health": "ok", "logs": logs, "disk": "unknown",
        "memory": "unknown", "load": "0 0 0", "uptime_h": 1.0,
    }


def test_long_log_is_truncated_at_a_line_start(status_module):
    line = "entry-" + "x" * 100 + "\n"
    result = status_module.truncate_log(line * 200)
    assert result.startswith("[... truncated]\n")
    assert len(result.encode()) <= status_module.LOG_BYTES_PER_SERVICE
    assert result.splitlines()[1].startswith("entry-")


def test_rendered_report_obeys_size_cap(status_module):
    logs = {f"service-{i}": "x" * 8_000 for i in range(40)}
    report = status_module.render_report("heartbeat", "running", "ok", None,
                                        make_info(logs))
    assert len(report.encode()) <= status_module.REPORT_MAX_BYTES


def test_prune_reports_removes_old_and_keeps_recent(status_module):
    reports = status_module.STATUS / "reports"
    old = reports / "2026" / "01" / "01-0000-heartbeat.md"
    recent = reports / "2026" / "12" / "01-0000-heartbeat.md"
    old.parent.mkdir(parents=True)
    recent.parent.mkdir(parents=True)
    old.write_text("old")
    recent.write_text("recent")

    status_module.prune_reports(datetime(2026, 12, 10, tzinfo=UTC))

    assert not old.exists()
    assert recent.exists()
    assert not (reports / "2026" / "01").exists()
