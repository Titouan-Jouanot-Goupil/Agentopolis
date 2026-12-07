"""Saved git credentials: the files, the credential helper wired through real git,
the deploy key and pinned host keys of the git containers."""

import io
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from city.projects import credentials, gittask
from city.projects.credentials import CredentialError

HOSTS = ["github.com", "gitlab.com"]
HAS_GIT = shutil.which("git") is not None
HAS_KEYGEN = shutil.which("ssh-keygen") is not None


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "git"
    d.mkdir(mode=0o2770)
    return d


def test_a_token_is_saved_once_mode_640_and_never_listed(root):
    c = credentials.save_token(root, "site", "gitlab.com", "oauth2", "glpat-abcdefgh12345678", HOSTS, by="alice")
    assert c == {"name": "site", "kind": "token", "host": "gitlab.com", "username": "oauth2",
                 "created_at": c["created_at"], "created_by": "alice"}
    f = root / "site.json"
    assert stat.S_IMODE(f.stat().st_mode) == 0o640
    assert json.loads(f.read_text())["token"] == "glpat-abcdefgh12345678"
    listed = credentials.list_all(root)
    assert listed == [c] and "glpat" not in json.dumps(listed)
    with pytest.raises(CredentialError, match="already exists"):
        credentials.save_token(root, "site", "gitlab.com", "oauth2", "glpat-other-token-123", HOSTS)
    assert json.loads(f.read_text())["token"] == "glpat-abcdefgh12345678"       # never overwritten
    assert not list(root.glob(".*"))                                            # no temporary file left


@pytest.mark.parametrize("name,host,user,token,error", [
    ("Site", "gitlab.com", "u", "glpat-abcdefgh", "lowercase"),
    ("../x", "gitlab.com", "u", "glpat-abcdefgh", "lowercase"),
    ("site", "example.com", "u", "glpat-abcdefgh", "host not allowed"),
    ("site", "gitlab.com", "", "glpat-abcdefgh", "user name"),
    ("site", "gitlab.com", "u", "short", "token"),
    ("site", "gitlab.com", "u", "has space inside", "token"),
    ("site", "gitlab.com", "u\nx", "glpat-abcdefgh", "user name"),
])
def test_bad_tokens_are_refused(root, name, host, user, token, error):
    with pytest.raises(CredentialError, match=error):
        credentials.save_token(root, name, host, user, token, HOSTS)
    assert not list(root.iterdir())


def test_a_missing_folder_is_reported(tmp_path):
    with pytest.raises(CredentialError, match="make-secrets"):
        credentials.save_token(tmp_path / "nope", "site", "gitlab.com", "u", "glpat-abcdefgh", HOSTS)
    assert credentials.list_all(tmp_path / "nope") == []


@pytest.mark.skipif(not HAS_KEYGEN, reason="no ssh-keygen")
def test_a_deploy_key_shows_only_its_public_half(root):
    c = credentials.create_key(root, "site", by="alice")
    assert c["kind"] == "ssh" and c["public_key"].startswith("ssh-ed25519 ") and c["public_key"].endswith(
        "agentopolis-site")
    data = json.loads((root / "site.json").read_text())
    assert "OPENSSH PRIVATE KEY" in data["private_key"]
    assert "PRIVATE" not in json.dumps(credentials.list_all(root))
    with pytest.raises(CredentialError, match="already exists"):
        credentials.create_key(root, "site")


def test_a_credential_must_fit_the_url(root):
    credentials.save_token(root, "tok", "gitlab.com", "oauth2", "glpat-abcdefgh", HOSTS)
    (root / "key.json").write_text(json.dumps({"kind": "ssh", "private_key": "x", "public_key": "ssh-ed25519 A"}))
    credentials.check_fits(root, "tok", "https", "gitlab.com")
    credentials.check_fits(root, "key", "ssh", "gitlab.com")
    with pytest.raises(CredentialError, match="SSH URL"):
        credentials.check_fits(root, "key", "https", "gitlab.com")
    with pytest.raises(CredentialError, match="HTTPS URL"):
        credentials.check_fits(root, "tok", "ssh", "gitlab.com")
    with pytest.raises(CredentialError, match="not github.com"):
        credentials.check_fits(root, "tok", "https", "github.com")
    with pytest.raises(CredentialError, match="no saved git credential"):
        credentials.check_fits(root, "gone", "https", "gitlab.com")
    (root / "link.json").symlink_to(root / "tok.json")
    with pytest.raises(CredentialError, match="no saved git credential"):
        credentials.path_of(root, "link")                                       # never through a link
    credentials.delete(root, "tok")
    assert [c["name"] for c in credentials.list_all(root)] == ["key"]


def helper(env_path, stdin: str, action="get") -> str:
    out = io.StringIO()
    old_env, old_out = os.environ.get(gittask.CREDENTIAL_ENV), sys.stdout
    os.environ[gittask.CREDENTIAL_ENV] = str(env_path)
    sys.stdout = out
    try:
        gittask.credential_helper(action, io.StringIO(stdin))
    finally:
        sys.stdout = old_out
        if old_env is None:
            os.environ.pop(gittask.CREDENTIAL_ENV, None)
        else:
            os.environ[gittask.CREDENTIAL_ENV] = old_env
    return out.getvalue()


def test_the_helper_answers_only_for_the_tokens_host_over_https(root):
    credentials.save_token(root, "tok", "gitlab.com", "oauth2", "glpat-abcdefgh", HOSTS)
    path = root / "tok.json"
    assert helper(path, "protocol=https\nhost=gitlab.com\n") == "username=oauth2\npassword=glpat-abcdefgh\n"
    assert helper(path, "protocol=https\nhost=github.com\n") == ""
    assert helper(path, "protocol=http\nhost=gitlab.com\n") == ""
    assert helper(path, "protocol=https\nhost=gitlab.com.evil.example\n") == ""
    assert helper(path, "protocol=https\nhost=gitlab.com\n", action="store") == ""
    assert helper(root / "gone.json", "protocol=https\nhost=gitlab.com\n") == ""


@pytest.mark.skipif(not HAS_GIT, reason="no git")
def test_git_gets_the_token_from_the_helper_and_nowhere_else(root, monkeypatch):
    credentials.save_token(root, "tok", "gitlab.com", "oauth2", "glpat-abcdefgh", HOSTS)
    monkeypatch.setenv(gittask.CREDENTIAL_ENV, str(root / "tok.json"))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    monkeypatch.setattr(gittask, "TMP", root.parent)
    env = gittask.git_env(True)
    assert "glpat" not in json.dumps(env)                    # not in the environment, the URL or an argument

    def fill(host):
        return subprocess.run(["git", "credential", "fill"], input=f"protocol=https\nhost={host}\n\n", env=env,
                              capture_output=True, text=True, timeout=30)
    r = fill("gitlab.com")
    assert r.returncode == 0 and "username=oauth2" in r.stdout and "password=glpat-abcdefgh" in r.stdout
    r = fill("github.com")                                    # another host: no answer, and no prompt
    assert r.returncode != 0 and "glpat" not in r.stdout + r.stderr
    assert "GIT_CONFIG_COUNT" not in gittask.git_env(False)   # local operations never see it


def test_a_deploy_key_is_copied_to_a_private_file_and_host_keys_are_pinned(root, monkeypatch, tmp_path):
    path = root / "key.json"
    fake = "-" * 5 + "BEGIN TEST KEY" + "-" * 5 + "\nabc\n" + "-" * 5 + "END TEST KEY" + "-" * 5   # not a key
    path.write_text(json.dumps({"kind": "ssh", "private_key": fake, "public_key": "ssh-ed25519 A"}))
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(gittask, "TMP", tmp)
    monkeypatch.setenv(gittask.CREDENTIAL_ENV, str(path))
    cmd = gittask.git_env(True)["GIT_SSH_COMMAND"]
    key = tmp / "city-git-key"
    assert f"-i {key}" in cmd and "IdentitiesOnly=yes" in cmd and "BatchMode=yes" in cmd
    assert stat.S_IMODE(key.stat().st_mode) == 0o600 and key.read_text().endswith("-----\n")
    known = (tmp / "city-known-hosts").read_text()
    assert "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl" in known
    assert "gitlab.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAfuCHKVTjquxvt6CM6tdG4SLp1Btn/nOeHHE5UOzRdf" in known
    monkeypatch.delenv(gittask.CREDENTIAL_ENV)
    assert "-i " not in gittask.git_env(True)["GIT_SSH_COMMAND"]       # no credential, no key


@pytest.mark.skipif(not HAS_KEYGEN, reason="no ssh-keygen")
def test_the_pinned_host_keys_have_the_published_fingerprints(tmp_path):
    published = {"github.com": "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU",
                 "gitlab.com": "SHA256:eUXGGm1YGsMAS7vkcx6JOJdOGHPem5gQp4taiCfCLB8"}
    for host, key in gittask.KNOWN_HOSTS.items():
        f = tmp_path / host
        f.write_text(f"{host} {key}\n")
        out = subprocess.run(["ssh-keygen", "-lf", str(f)], capture_output=True, text=True, check=True).stdout
        assert out.split()[1] == published[host]
