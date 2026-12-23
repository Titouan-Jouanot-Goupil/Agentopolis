"""The restore: what a backup holds, the refusals, the admin's to-do list, and ops/restore.py with a fake Docker."""

import importlib.util
import io
import sys
import tarfile
from pathlib import Path

import pytest

from city.security import backup, restore as core
from city.tester import restore as tester_restore
from city.tester.run import TestRun

OPS = Path(__file__).resolve().parent.parent / "ops" / "restore.py"
SECRET = "s3cr3t-value-" + "xyz"


@pytest.fixture
def source(tmp_path, monkeypatch):
    """A city with settings, two workers and notes, backed up; returns (dump path, backups folder)."""
    src = tmp_path / "src"
    (src / "workers").mkdir(parents=True)
    (src / "projects").mkdir()
    (src / "settings.toml").write_text(f'public_url = "https://example.com"\napi_key = "{SECRET}"\n')
    (src / "workers" / "codex.toml").write_text(f'adapter = "codex"\ntoken = "{SECRET}"\n')
    (src / "workers" / "aider.toml").write_text('adapter = "aider"\n')
    (src / "projects" / "CLAUDE.md").write_text("notes")
    monkeypatch.setenv("CITY_ROOT", str(src))
    monkeypatch.setattr(backup, "BACKUPS", tmp_path / "backups")
    archive = backup.files_archive("20261210-030000")
    dump = archive.with_name("city-20261210-030000.dump")
    dump.write_bytes(b"PGDMP" + b"\0" * 20)
    return dump


def test_find_and_load(source):
    assert core.find("latest") == source
    assert core.find("20261210-030000") == source
    b = core.load(source)
    assert set(b.members) == {"settings.toml", "planner-notes/CLAUDE.md", "workers/codex.toml", "workers/aider.toml"}
    with pytest.raises(core.RestoreError):
        core.find("20200101-000000")


def test_load_refuses_a_file_that_is_not_a_dump(tmp_path):
    bad = tmp_path / "city-x.dump"
    bad.write_bytes(b"hello")
    with pytest.raises(core.RestoreError):
        core.load(bad)


def test_load_ignores_unexpected_members(source):
    archive = source.with_name("city-20261210-030000.files.tar.gz")
    with tarfile.open(archive, "r:gz") as old:
        members = {m.name: old.extractfile(m).read() for m in old.getmembers()}
    members.update({"../evil.toml": b"x", "workers/../x.toml": b"x", "secrets/db_password": b"x"})
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    assert "secrets/db_password" not in core.load(source).members
    assert not any("evil" in m or ".." in m for m in core.load(source).members)


def test_report_and_todo_never_hold_a_value(source, tmp_path):
    b = core.load(source)
    text = core.report(b, tmp_path / "empty") + "\n".join(core.todo(b))
    assert SECRET not in text
    assert "api_key" in text and "token" in text
    assert "codex.toml (codex)" in text and "planner" in text
    assert "new       settings.toml" in text


def test_put_files_on_an_empty_root(source, tmp_path):
    root = tmp_path / "new"
    done = core.put_files(core.load(source), root)
    assert "settings.toml" in done and "projects/CLAUDE.md" in done and "workers/codex.toml" in done
    assert (root / "settings.toml").stat().st_mode & 0o777 == 0o660
    assert "(hidden)" in (root / "workers" / "codex.toml").read_text()
    assert not (root / "app").exists()          # no code folder: the admin's rules have nowhere to go


def test_put_files_saves_what_it_replaces(source, tmp_path):
    root, safety = tmp_path / "new", tmp_path / "safety"
    (root).mkdir()
    (root / "settings.toml").write_text(f'api_key = "{SECRET}-live"\n')
    core.put_files(core.load(source), root, safety)
    assert (safety / "settings.toml").read_text() == f'api_key = "{SECRET}-live"\n'
    assert "(hidden)" in (root / "settings.toml").read_text()


def test_put_files_refuses_a_link(source, tmp_path):
    root = tmp_path / "new"
    root.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (root / "workers").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(core.RestoreError):
        core.put_files(core.load(source), root)
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_holds_city(tmp_path):
    app, root = tmp_path / "app", tmp_path / "city"
    (app / "ops" / "workers").mkdir(parents=True)
    (app / "settings.example.toml").write_text("a = 1\n")
    (app / "ops" / "workers" / "w.toml").write_text("x = 1\n")
    (root / "workers").mkdir(parents=True)
    (root / "settings.toml").write_text("a = 1\n")
    (root / "workers" / "w.toml").write_text("x = 1\n")
    assert core.holds_city(root, app) == []                     # only what make-secrets.sh creates
    (root / "settings.toml").write_text("a = 2\n")
    (root / "workers" / "mine.toml").write_text("y = 1\n")
    assert len(core.holds_city(root, app)) == 2


def test_safe_tail_drops_row_data():
    out = "pg_restore: error: COPY failed\nCONTEXT:  COPY admins, line 1: \"bob\t$argon2id$...\"\nDETAIL: x\n"
    assert core.safe_tail(out) == "pg_restore: error: COPY failed"


# ---------- ops/restore.py with a fake docker ----------

@pytest.fixture
def ops(monkeypatch):
    if not OPS.exists():
        pytest.skip("ops/ is not in this image")
    spec = importlib.util.spec_from_file_location("ops_restore", OPS)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "ops_restore", mod)
    spec.loader.exec_module(mod)
    calls = []

    def fake(cmd, *, stdin=None, stdout=None, cwd=None, check=True):
        calls.append(cmd[2:] if cmd[:2] == ["docker", "compose"] else cmd)
        if cmd[-2:] == ["-q", "db"]:
            return 0, mod.state["running"]
        if "psql" in cmd:
            return 0, mod.state["rows"]
        if stdout:
            stdout.write(b"PGDMP safety")
        return 0, ""

    mod.state = {"running": "", "rows": "0"}
    mod.calls = calls
    monkeypatch.setattr(mod, "run", fake)
    return mod


def empty_target(tmp_path):
    root = tmp_path / "target"
    root.mkdir()
    return root


def test_check_changes_nothing(ops, source, tmp_path, capsys):
    root = empty_target(tmp_path)
    assert ops.main(["--check", "--root", str(root), "latest"]) == 0
    out = capsys.readouterr().out
    assert "settings.toml" in out and SECRET not in out and "empty" in out
    assert list(root.iterdir()) == []
    assert not any(c[:1] == ["stop"] for c in ops.calls)


def test_check_reports_what_is_missing(ops, source, tmp_path, capsys):
    source.with_name("city-20261210-030000.files.tar.gz").unlink()
    assert ops.main(["--check", "--root", str(tmp_path), "latest"]) == 1
    assert "Missing from the backup: the files archive" in capsys.readouterr().out


def test_restore_on_an_empty_city(ops, source, tmp_path, capsys):
    root = empty_target(tmp_path)
    assert ops.main(["--root", str(root), "latest"]) == 0
    out = capsys.readouterr().out
    assert SECRET not in out and "What only you can do now" in out and "Log in the worker codex.toml" in out
    assert (root / "settings.toml").exists()
    order = [c[0] for c in ops.calls if c[0] in ("stop", "up", "exec")]
    assert order[0] == "stop" and order[-1] == "up"
    assert any("pg_restore" in c for c in ops.calls)
    assert not (root / "backups").exists()


def test_restore_refuses_a_city_that_holds_data(ops, source, tmp_path, capsys):
    root = empty_target(tmp_path)
    (root / "secrets").mkdir()
    (root / "secrets" / "db_password").write_text("x")
    ops.state.update(running="abc\n", rows="3")
    assert ops.main(["--root", str(root), "latest"]) == 2
    assert "Refused" in capsys.readouterr().err
    assert not any(c[:1] == ["stop"] for c in ops.calls)
    assert not any("pg_restore" in c for c in ops.calls)


def test_restore_replaces_a_city_after_backing_it_up(ops, source, tmp_path):
    root = empty_target(tmp_path)
    (root / "secrets").mkdir()
    (root / "secrets" / "db_password").write_text("x")
    (root / "settings.toml").write_text(f'api_key = "{SECRET}-live"\n')
    ops.state.update(running="abc\n", rows="3")
    assert ops.main(["--root", str(root), "--replace-city", "--no-start", "latest"]) == 0
    saved = next((root / "backups").glob("before-restore-*"))
    assert (saved / "database.dump").read_bytes().startswith(b"PGDMP")
    assert SECRET in (saved / "settings.toml").read_text()
    assert "(hidden)" in (root / "settings.toml").read_text()
    # the safety dump comes before the restore
    kinds = ["pg_dump" if "pg_dump" in c else "pg_restore" if "pg_restore" in c else "" for c in ops.calls]
    assert kinds.index("pg_dump") < kinds.index("pg_restore")
    assert ["up", "-d"] not in ops.calls          # --no-start


# ---------- the tester's file step ----------

def test_tester_checks_the_files_on_an_empty_root(source, tmp_path, monkeypatch):
    monkeypatch.setattr(tester_restore, "WORKDIR", tmp_path / "work")
    run = TestRun.__new__(TestRun)
    run.findings, run.summary, run.log = [], {}, lambda *_: None
    run.find = lambda *a, **k: run.findings.append(a)
    tester_restore.check_files(run, source)
    assert run.findings == [] and run.summary["files"]["restored"] == 4
    assert run.summary["files"]["hidden_values"] == 2
