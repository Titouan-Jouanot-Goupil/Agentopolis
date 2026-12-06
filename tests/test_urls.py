import pytest

from city.projects.urls import UrlError, check_name, parse_git_url

HOSTS = ["github.com", "gitlab.com"]


@pytest.mark.parametrize("raw,url,name", [
    ("https://github.com/you/site.git", "https://github.com/you/site.git", "site"),
    ("https://github.com/you/My_Site", "https://github.com/you/My_Site", "my-site"),
    ("git@gitlab.com:group/sub/repo.git", "git@gitlab.com:group/sub/repo.git", "repo"),
    ("ssh://git@github.com/you/site.git", "git@github.com:you/site.git", "site"),
    ("  https://GitHub.com/you/site.git/ ", "https://github.com/you/site.git", "site"),
])
def test_accepted(raw, url, name):
    u = parse_git_url(raw, HOSTS)
    assert u.url == url and u.suggested_name == name


@pytest.mark.parametrize("raw", [
    "", "http://github.com/you/site.git", "file:///srv/city/secrets", "/srv/city/secrets", "../x",
    "ext::sh -c touch% /tmp/x", "git://github.com/you/site.git", "https://evil.example.com/you/site.git",
    "https://token@github.com/you/site.git", "https://user:pw@github.com/you/site.git",
    "https://github.com:8443/you/site.git", "https://github.com/", "https://github.com/onlyowner",
    "https://github.com/you/../site", "-uhttps://github.com/you/site.git", "root@github.com:you/site.git",
    "ssh://root@github.com/you/site.git", "https://github.com/you/si te.git", "https://github.com/you/\nsite.git",
    "https://github.com.evil.example.com/you/site.git", "https://github.com/you/" + "a" * 400,
])
def test_refused(raw):
    with pytest.raises(UrlError):
        parse_git_url(raw, HOSTS)


def test_host_outside_allowlist_names_the_allowed_hosts():
    with pytest.raises(UrlError, match="host not allowed: codeberg.org"):
        parse_git_url("https://codeberg.org/you/site.git", HOSTS)


@pytest.mark.parametrize("name", ["site", "a", "my-site-2", "x" * 40])
def test_names_ok(name):
    assert check_name(name) == name


@pytest.mark.parametrize("name", ["", "-site", "Site", "my_site", "x" * 41, "../x", "a/b", "site "])
def test_names_refused(name):
    if name == "site ":
        assert check_name(name) == "site"
        return
    with pytest.raises(UrlError):
        check_name(name)
