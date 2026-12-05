import pytest

from city.auth import passwords

GOOD = "correct-horse-battery-9"


@pytest.mark.parametrize(
    "pw, missing",
    [
        ("Ab1!" * 4 + "xyz", "20 characters"),          # 19 characters
        ("abcdefghijklmnopqrstu1", "symbol"),
        ("abcdefghijklmnopqrst!!", "digit"),
        ("12345678901234567890!!", "letter"),
        ("", "20 characters"),
    ],
)
def test_weak_passwords_refused(pw, missing):
    found = passwords.problems(pw)
    assert any(missing in p for p in found), found


def test_19_characters_refused_20_accepted():
    assert passwords.problems("a1!" + "x" * 16)            # 19
    assert passwords.problems("a1!" + "x" * 17) == []      # 20


def test_good_password_accepted():
    assert passwords.problems(GOOD) == []


def test_space_is_not_a_symbol():
    assert any("symbol" in p for p in passwords.problems("abc def ghi jkl mno 12"))


def test_hash_is_argon2_and_verifies():
    h = passwords.hash_password(GOOD)
    assert h.startswith("$argon2id$")
    assert GOOD not in h
    assert passwords.verify_password(h, GOOD)
    assert not passwords.verify_password(h, GOOD + "x")
    assert not passwords.verify_password("not-a-hash", GOOD)


def test_hash_refuses_weak_password():
    with pytest.raises(ValueError):
        passwords.hash_password("short")


def test_generated_passwords_meet_rule():
    for _ in range(50):
        pw = passwords.generate_password()
        assert len(pw) == 32
        assert passwords.problems(pw) == []
    assert len({passwords.generate_password() for _ in range(20)}) == 20
