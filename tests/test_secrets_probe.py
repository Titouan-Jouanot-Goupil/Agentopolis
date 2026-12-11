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

