"""The website runs the INSTALLED package, not this folder: a file that pyproject.toml's
package-data leaves out is missing there, though every test that reads the folder passes
(the City map's designs were, from 0.9.64 to 0.9.89)."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path, PurePosixPath

import pytest

REPO = Path(__file__).resolve().parents[1]
CITY = REPO / "city"


def data_files() -> list[str]:
    return sorted(f.relative_to(CITY).as_posix() for f in CITY.rglob("*")
                  if f.is_file() and f.suffix not in (".py", ".pyc") and "__pycache__" not in f.parts)


def test_package_data_names_every_file_of_the_city():
    patterns = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["city"]
    left_out = [f for f in data_files() if not any(PurePosixPath(f).full_match(p) for p in patterns)]
    assert left_out == []


def test_the_installed_copy_has_them_too():
    """In the image, beside the folder the tests read. Skipped where the city is not installed."""
    code = "import city, pathlib; print(pathlib.Path(city.__file__).parent)"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    out = subprocess.run([sys.executable, "-P", "-c", code], cwd="/", env=env, capture_output=True, text=True)
    installed = Path(out.stdout.strip() or "/nonexistent")
    if out.returncode or not installed.is_dir() or installed == CITY or REPO != Path("/app"):
        pytest.skip("no installed copy of this very code")
    assert [f for f in data_files() if not (installed / f).is_file()] == []
