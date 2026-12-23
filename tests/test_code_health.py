"""A ratchet on the marks of AUDIT.md: the code may get simpler, not more tangled. When one of
these fails, split the function or say why in AUDIT.md and move the limit in the same commit."""

import sys
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[1] / "ops"
if not (OPS / "code_health.py").is_file():          # the city-app image has no ops/
    pytest.skip("checks the repository checkout", allow_module_level=True)
sys.path.insert(0, str(OPS))
import code_health  # noqa: E402

# Tangled before the rule existed: each may only shrink.
KNOWN = {"_fill": 83, "start_jobs": 56, "_run": 53, "_run_job": 47, "worker_view": 46,
         "build": 45, "__post_init__": 41}


@pytest.fixture(scope="module")
def health():
    return code_health.measure()


def test_the_share_of_tangled_code_does_not_grow(health):
    assert health["noodle"] <= 18.0


def test_no_new_function_is_a_maze(health):
    mazes = {f["name"]: f["paths"] for f in health["functions"] if f["paths"] > 40}
    assert {n: p for n, p in mazes.items() if p > KNOWN.get(n, 40)} == {}


def test_failures_are_heard(health):
    assert len(health["silent"]) <= 10, health["silent"]


def test_no_file_grows_past_reading(health):
    assert {f: v["lines"] for f, v in health["files"].items() if v["lines"] > 1100} == {}


def test_what_the_script_counts():
    import ast
    func = ast.parse("def f(a):\n if a and b or c:\n  return [x for x in a if x]\n def g():\n  if a: pass\n").body[0]
    assert code_health.paths(func) == 5                     # 1 + if + and + or + the comprehension; g apart
    quiet = ast.parse("try:\n a()\nexcept Exception:\n pass\ntry:\n a()\nexcept OSError:\n pass\n")
    assert [code_health.silent(h) for h in ast.walk(quiet) if isinstance(h, ast.ExceptHandler)] == [True, False]
