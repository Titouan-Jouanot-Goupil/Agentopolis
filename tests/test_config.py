import pytest

from city.config import ConfigError, Settings, load_settings, normalize_base_path, read_secret


def test_defaults_without_file(tmp_path):
    s = load_settings(str(tmp_path / "missing.toml"))
    assert s.base_path == "/city"
    assert s.port == 3032
    assert s.allow_paid_workers is False
    assert s.city_update_repo == ""
    assert s.city_update_mode == "notify"
    assert s.previews_keep_days == 2


def test_preview_retention_setting_bounds():
    assert Settings(previews_keep_days=0).previews_keep_days == 0
    with pytest.raises(ConfigError, match="previews_keep_days"):
        Settings(previews_keep_days=3651)


def test_file_and_overrides(tmp_path):
    f = tmp_path / "settings.toml"
    f.write_text('base_path = "/town/"\nport = 4000\nallow_paid_workers = false\nmystery = 1\n')
    s = load_settings(str(f), port=5000)
    assert s.base_path == "/town"
    assert s.port == 5000
    assert s.unknown_keys == ["mystery"]


@pytest.mark.parametrize("raw, want", [("/city", "/city"), ("city/", "/city"), ("/a/b/", "/a/b")])
def test_base_path_normalized(raw, want):
    assert normalize_base_path(raw) == want


@pytest.mark.parametrize("raw", ["/", "", "/a b", "/x?y"])
def test_bad_base_path(raw):
    with pytest.raises(ConfigError):
        normalize_base_path(raw)


def test_bad_port():
    with pytest.raises(ConfigError):
        Settings(port=0)


@pytest.mark.parametrize("mode", ["", "automatic", "AUTO"])
def test_bad_city_update_mode(mode):
    with pytest.raises(ConfigError, match="city_update_mode"):
        Settings(city_update_mode=mode)


@pytest.mark.parametrize("repo", ["owner", "owner/repo/extra", "https://example.test/repo", "/repo", "owner/"])
def test_bad_city_update_repo(repo):
    with pytest.raises(ConfigError, match="city_update_repo"):
        Settings(city_update_repo=repo)


def test_secrets(tmp_path, monkeypatch):
    (tmp_path / "db_password").write_text("s3cret\n")
    assert read_secret("db_password", str(tmp_path)) == "s3cret"
    with pytest.raises(ConfigError):
        read_secret("missing", str(tmp_path))
    with pytest.raises(ConfigError):
        read_secret("../etc/passwd", str(tmp_path))
    monkeypatch.setenv("CITY_SECRETS_DIR", str(tmp_path))
    assert load_settings(str(tmp_path / "none.toml")).secret("db_password") == "s3cret"
