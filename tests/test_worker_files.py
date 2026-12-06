from pathlib import Path

import pytest

from city.workers.files import file_status, load_worker_file, paid_unlocked, scan

LOCAL = """
name = "Local"
adapter = "aider"
capabilities = ["cheap", "code"]
max_running = 1
enabled = true
[cost]
class = "free"
[model]
name = "ollama_chat/qwen2.5-coder:3b"
endpoint = "http://ollama:11434"
"""


def write(tmp_path: Path, text: str, name: str = "w.toml") -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


def test_example_worker_file_in_repo_is_valid():
    repo = Path(__file__).resolve().parents[1]
    files = list((repo / "ops" / "workers").glob("*.toml"))
    if not files:
        pytest.skip("ops/ is not in this image")
    for f in files:
        wf = load_worker_file(f)
        assert wf.errors == [] and wf.cost_class in ("free", "included")
        assert file_status(wf, allow_paid_workers=False) == ("idle", None)


def test_free_worker(tmp_path):
    wf = load_worker_file(write(tmp_path, LOCAL))
    assert wf.errors == []
    assert (wf.cost_class, wf.image, wf.network) == ("free", "city-worker-aider:latest", "models")
    assert file_status(wf, False) == ("idle", None)


def test_disabled(tmp_path):
    wf = load_worker_file(write(tmp_path, LOCAL.replace("enabled = true", "enabled = false")))
    assert file_status(wf, False)[0] == "disabled"


@pytest.mark.parametrize("cost", ["", "[cost]\nnote = 'x'", "[cost]\nclass = 'cheap'", "[cost]\nclass = 'FREE'"])
def test_missing_or_unknown_cost_class_is_paid_and_locked(tmp_path, cost):
    text = LOCAL.replace('[cost]\nclass = "free"', cost)
    wf = load_worker_file(write(tmp_path, text))
    assert wf.cost_class == "paid"
    status, reason = file_status(wf, allow_paid_workers=True)
    assert status == "locked" and "Paid" in reason


def test_paid_file_is_refused_while_any_lock_is_closed(tmp_path):
    text = LOCAL.replace('class = "free"', 'class = "paid"\ni_accept_charges = true\nmonthly_cap_eur = 5')
    wf = load_worker_file(write(tmp_path, text))
    assert wf.cost_class == "paid" and wf.i_accept_charges and wf.monthly_cap_eur == 5
    assert file_status(wf, allow_paid_workers=False)[0] == "locked"
    assert file_status(wf, allow_paid_workers=True, paid_confirmed=False)[0] == "locked"
    assert not paid_unlocked(wf, True, False)
    assert paid_unlocked(wf, True, True)
    no_accept = load_worker_file(write(tmp_path, text.replace("i_accept_charges = true", ""), "b.toml"))
    assert not paid_unlocked(no_accept, True, True)
    no_cap = load_worker_file(write(tmp_path, text.replace("monthly_cap_eur = 5", ""), "c.toml"))
    assert not paid_unlocked(no_cap, True, True)


@pytest.mark.parametrize("change,needle", [
    (('adapter = "aider"', 'adapter = "magic"'), "adapter must be"),
    (('adapter = "aider"', 'adapter = "codex"'), "not built yet"),
    (('capabilities = ["cheap", "code"]', 'capabilities = ["everything"]'), "capabilities"),
    (('capabilities = ["cheap", "code"]', 'capabilities = []'), "capabilities"),
    (("max_running = 1", "max_running = 99"), "max_running"),
    (('name = "ollama_chat/qwen2.5-coder:3b"', ""), "needs [model] name"),
    (("enabled = true", 'enabled = true\nimage = "Bad Image!"'), "invalid image"),
    (("enabled = true", 'enabled = true\nnetwork = "host"'), "network must be"),
])
def test_invalid_files_are_errors(tmp_path, change, needle):
    wf = load_worker_file(write(tmp_path, LOCAL.replace(*change)))
    status, reason = file_status(wf, False)
    assert status == "error" and needle in reason


def test_bad_toml_is_paid_and_locked(tmp_path):
    wf = load_worker_file(write(tmp_path, "name = [unclosed"))
    assert wf.cost_class == "paid" and file_status(wf, True)[0] == "locked"


def test_scan_skips_symlinks_and_other_files(tmp_path):
    write(tmp_path, LOCAL, "local.toml")
    write(tmp_path, "x", "notes.txt")
    (tmp_path / "link.toml").symlink_to(tmp_path / "local.toml")
    assert [w.slug for w in scan(tmp_path)] == ["local"]
    assert scan(tmp_path / "missing") == []
