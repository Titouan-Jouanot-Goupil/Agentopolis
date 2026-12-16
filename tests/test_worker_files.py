import os
from pathlib import Path

import pytest

from city.workers.files import (cap_status, file_status, load_worker_file, load_worker_text, paid_unlocked,
                                read_worker_text, remove_worker_file, render_worker_file, save_worker_file, scan,
                                set_capabilities, set_enabled, toml_str)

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
        assert wf.errors == [] and wf.cost_class in ("free", "included"), (f, wf.errors)
        assert file_status(wf, allow_paid_workers=False) in (("idle", None), ("disabled", None))


def test_free_worker(tmp_path):
    wf = load_worker_file(write(tmp_path, LOCAL))
    assert wf.errors == []
    assert (wf.cost_class, wf.image, wf.network) == ("free", "city-worker-aider:latest", "models")
    assert (wf.rank, wf.save_for) == (50, [])
    assert (wf.config["rank"], wf.config["save_for"]) == (50, [])
    assert file_status(wf, False) == ("idle", None)


def test_worker_rank_and_save_for_are_parsed():
    text = LOCAL.replace('capabilities = ["cheap", "code"]', 'capabilities = ["cheap", "code", "hard"]')
    text = text.replace("[cost]", 'rank = 90\nsave_for = ["hard"]\n[cost]')
    wf = load_worker_text("ranked", text)
    assert wf.errors == [] and (wf.rank, wf.save_for) == (90, ["hard"])


def test_optional_quota_values_are_positive_integers(tmp_path):
    text = LOCAL + "\n[quota]\ntokens = 5000\nwindow_hours = 5\n"
    wf = load_worker_text("local", text)
    assert wf.quota == {"tokens": 5000, "window_hours": 5}
    invalid = load_worker_text("local", LOCAL + "\n[quota]\ntokens = true\nwindow_hours = -1\n")
    assert invalid.quota == {}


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
    (('adapter = "aider"', 'adapter = "command"'), "not built yet"),
    (('adapter = "aider"', 'adapter = "codex"\nnetwork = "models"'), "needs network = \"egress\""),
    (('capabilities = ["cheap", "code"]', 'capabilities = ["everything"]'), "capabilities"),
    (('capabilities = ["cheap", "code"]', 'capabilities = []'), "capabilities"),
    (("max_running = 1", "max_running = 99"), "max_running"),
    (("enabled = true", "enabled = true\nrank = 0"), "rank must be"),
    (("enabled = true", "enabled = true\nrank = 101"), "rank must be"),
    (("enabled = true", "enabled = true\nrank = true"), "rank must be"),
    (("enabled = true", 'enabled = true\nsave_for = ["research"]'), "save_for must be"),
    (("enabled = true", 'enabled = true\nsave_for = "code"'), "save_for must be"),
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


# ---------- phase 3: the files the website writes ----------

FORM = {"slug": "local-2", "name": 'Local "two"', "adapter": "aider", "capabilities": ["cheap", "code"],
        "rank": 90, "save_for": ["code"], "max_running": 1, "enabled": False, "cost_class": "free",
        "cost_note": "CPU \\ only\nreally",
        "model_name": "ollama_chat/qwen2.5-coder:3b", "model_endpoint": "http://ollama:11434",
        "model_edit_format": "whole", "network": "", "job_minutes": 45}


def test_rendered_file_round_trips():
    text = render_worker_file(FORM)
    wf = load_worker_text("local-2", text)
    assert wf.errors == []
    assert (wf.rank, wf.save_for) == (90, ["code"])
    assert 'rank         = 90' in text and 'save_for     = ["code"]' in text
    assert (wf.name, wf.cost_note, wf.network, wf.enabled) == ('Local "two"', "CPU \\ only\nreally", "models", False)
    assert wf.model == {"name": "ollama_chat/qwen2.5-coder:3b", "endpoint": "http://ollama:11434", "edit_format": "whole"}
    assert file_status(wf, False) == ("disabled", None)


def test_toml_strings_escape_control_characters():
    import tomllib

    nasty = 'a"b\\c\x00\x1f\x7f\u00e9\U0001F600\n'
    assert tomllib.loads(f"x = {toml_str(nasty)}")["x"] == nasty
    # A value cannot end the string and add keys of its own.
    injected = render_worker_file({**FORM, "name": 'x"\n[cost]\nclass = "paid'})
    assert load_worker_text("w", injected).name == 'x"\n[cost]\nclass = "paid'[:80]


def test_rendered_codex_and_paid_files():
    codex = load_worker_text("codex", render_worker_file({**FORM, "adapter": "codex", "model_name": "",
                                                          "model_endpoint": "", "model_edit_format": "",
                                                          "codex_sandbox": "container"}))
    assert codex.errors == [] and codex.network == "egress" and codex.login and codex.options == {"sandbox": "container"}
    paid = load_worker_text("p", render_worker_file({**FORM, "cost_class": "paid", "i_accept_charges": True,
                                                     "monthly_cap_eur": 2.5, "max_running": 3}))
    assert paid.cost_class == "paid" and paid.i_accept_charges and paid.monthly_cap_eur == 2.5
    assert paid.effective_max_running == 1                   # one paid run at a time
    assert file_status(paid, True, False)[0] == "locked"
    assert "PAID not typed" in file_status(paid, True, False)[1]
    assert file_status(paid, True, True) == ("disabled", None)


def test_cap_status():
    assert cap_status(5.0, 0.0) == (True, None)
    assert cap_status(5.0, 4.99)[0] is True
    ok, why = cap_status(5.0, 5.0)
    assert not ok and "monthly cap reached" in why
    assert cap_status(None, 0.0)[0] is False


def test_set_enabled_keeps_comments_and_tables():
    text = "# my worker\nname = 'x'   # keep me\nenabled = true  # on\n\n[cost]\nclass = 'free'\n[limits]\nenabled = true\n"
    off = set_enabled(text, False)
    assert "enabled = false  # on" in off and "# keep me" in off and off.count("enabled = true") == 1   # [limits] kept
    assert set_enabled(off, True) == text
    added = set_enabled("name = 'x'\n[cost]\nclass = 'free'\n", True)
    assert load_worker_text("w", added).enabled is True and added.index("enabled") < added.index("[cost]")
    with pytest.raises(ValueError):
        set_enabled("name = [broken", True)


def test_set_capabilities_keeps_other_keys_and_comments():
    import tomllib

    text = '''name = "Local"
adapter = "aider"
capabilities = [
  "code", # coding
  "cheap", # low-cost
] # worker capabilities
# Keep this note.
[cost]
class = "free"
'''
    updated = set_capabilities(text, ["research", "hard"])
    data = tomllib.loads(updated)
    assert data["capabilities"] == ["research", "hard"]
    assert data["name"] == "Local" and data["adapter"] == "aider" and data["cost"]["class"] == "free"
    assert "# coding" in updated and "# low-cost" in updated and "# worker capabilities" in updated
    assert "# Keep this note." in updated


def test_save_read_remove(tmp_path):
    save_worker_file(tmp_path, "w1", LOCAL, create=True)
    assert read_worker_text(tmp_path, "w1") == LOCAL
    assert oct(os.stat(tmp_path / "w1.toml").st_mode & 0o777) == "0o660"
    with pytest.raises(FileExistsError):
        save_worker_file(tmp_path, "w1", "other", create=True)
    save_worker_file(tmp_path, "w1", LOCAL.replace("enabled = true", "enabled = false"))
    assert "enabled = false" in read_worker_text(tmp_path, "w1")
    assert [p.name for p in tmp_path.iterdir()] == ["w1.toml"]          # no temporary file left
    (tmp_path / "link.toml").symlink_to(tmp_path / "w1.toml")
    assert read_worker_text(tmp_path, "link") is None                    # never through a symlink
    with pytest.raises(ValueError):
        save_worker_file(tmp_path, "../evil", LOCAL)
    assert remove_worker_file(tmp_path, "w1") and not remove_worker_file(tmp_path, "w1")


def test_dotfiles_are_not_worker_files(tmp_path):
    write(tmp_path, LOCAL, ".w1.tmp-abc.toml")
    assert scan(tmp_path) == []
