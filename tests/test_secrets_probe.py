import json
import os
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "city" / "tester" / "secrets_probe.py"


def test_probe_reports_paths_without_secret_contents(tmp_path):
    (tmp_path / "run/secrets").mkdir(parents=True)
    (tmp_path / "run/secrets/db_password").write_bytes(b"never-print-this-db-password")
    (tmp_path / "srv/city/secrets/git").mkdir(parents=True)
    (tmp_path / "srv/city/secrets/git/project.json").write_bytes(b"never-print-this-git-token")
    (tmp_path / "srv/city/settings.toml").write_bytes(b"never-print-this-setting")

    env = {key: value for key, value in os.environ.items()
           if "TOKEN" not in key.upper() and "KEY" not in key.upper()
           and "SECRET" not in key.upper() and "PASSWORD" not in key.upper()}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--where", "unit-test", "--root", str(tmp_path)],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    output = result.stdout
    report = json.loads(output)

    assert report["where"] == "unit-test"
    paths = {item["path"] for item in report["readable"]}
    assert "/run/secrets/db_password" in paths
    assert "/srv/city/secrets/git/project.json" in paths
    assert "/srv/city/settings.toml" in paths
    for secret in (b"never-print-this-db-password", b"never-print-this-git-token",
                   b"never-print-this-setting"):
        assert secret.decode() not in output


def test_the_public_signature_id_of_the_python_images_is_no_secret(monkeypatch):
    from city.tester import secrets_probe

    def names():
        return {x["path"] for x in secrets_probe.probe("unit-test", "/nowhere")["readable"]}

    monkeypatch.setenv("GPG_KEY", "7169605F62C751356D054A26A821E680E5FA6305")      # as in python:3.13-slim
    assert "env:GPG_KEY" not in names()
    monkeypatch.setenv("GPG_KEY", "-----BEGIN PGP PRIVATE KEY BLOCK-----")          # anything else still counts
    monkeypatch.setenv("SIGNING_KEY", "7169605F62C751356D054A26A821E680E5FA6305")
    assert {"env:GPG_KEY", "env:SIGNING_KEY"} <= names()
