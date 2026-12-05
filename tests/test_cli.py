import asyncio
from types import SimpleNamespace

import pytest

from city import cli
from city.auth.passwords import verify_password

from .conftest import MemoryStore

GOOD = "correct-horse-battery-9"


def args(name="alice", generate=False, yes=False):
    return SimpleNamespace(name=name, generate=generate, yes=yes)


def run(coro):
    return asyncio.run(coro)


def test_create_with_typed_password():
    store = MemoryStore()
    assert run(cli.admin_create(store, args(), password_input=lambda n: GOOD)) == 0
    assert verify_password(store.admins["alice"].password_hash, GOOD)


def test_create_generate_prints_password_once(capsys):
    store = MemoryStore()
    run(cli.admin_create(store, args(generate=True)))
    out = capsys.readouterr().out.splitlines()
    pw = out[-1]
    assert len(pw) == 32
    assert verify_password(store.admins["alice"].password_hash, pw)


@pytest.mark.parametrize("weak", ["a1!" + "x" * 16, "abcdefghijklmnopqrstu1", "short1!"])
def test_create_refuses_weak_password(weak):
    store = MemoryStore()
    with pytest.raises(cli.CliError):
        run(cli.admin_create(store, args(), password_input=lambda n: weak))
    assert not store.admins


def test_ask_password_rejects_19_chars_and_no_symbol(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["a1!" + "x" * 16, "abcdefghijklmnopqrstu1", GOOD, GOOD])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.ask_password("alice") == GOOD
    err = capsys.readouterr().err
    assert "20 characters" in err and "symbol" in err


def test_ask_password_mismatch_then_give_up(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter([GOOD, GOOD + "x"] * 3)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    with pytest.raises(cli.CliError):
        cli.ask_password("alice")


def test_ask_password_needs_tty(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(cli.CliError):
        cli.ask_password("alice")


def test_duplicate_and_bad_names():
    store = MemoryStore()
    run(cli.admin_create(store, args(generate=True)))
    with pytest.raises(cli.CliError):
        run(cli.admin_create(store, args(generate=True)))
    for bad in ["Alice", "-x", "a b", "", "x" * 33, "../root"]:
        with pytest.raises(cli.CliError):
            run(cli.admin_create(store, args(name=bad, generate=True)))


def test_list_reset_delete(capsys):
    store = MemoryStore()
    run(cli.admin_create(store, args(generate=True)))
    run(cli.admin_list(store, args()))
    assert "alice" in capsys.readouterr().out
    run(cli.admin_reset(store, args(), password_input=lambda n: GOOD))
    assert verify_password(store.admins["alice"].password_hash, GOOD)
    with pytest.raises(cli.CliError):
        run(cli.admin_delete(store, args(), confirm_input=lambda p: "bob"))
    assert "alice" in store.admins
    run(cli.admin_delete(store, args(), confirm_input=lambda p: "alice"))
    assert not store.admins
    with pytest.raises(cli.CliError):
        run(cli.admin_reset(store, args(generate=True)))


def test_parser():
    p = cli.build_parser()
    a = p.parse_args(["admin", "create", "bob", "--generate"])
    assert (a.command, a.admin_command, a.name, a.generate) == ("admin", "create", "bob", True)
    a = p.parse_args(["web", "--port", "3032", "--base-path", "/city"])
    assert (a.port, a.base_path) == (3032, "/city")
