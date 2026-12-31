#!/usr/bin/env python3
"""The city's code in numbers, for AUDIT.md: `python3 ops/code_health.py [--json]`.

Standard library only, a second or two. Three of the marks of AUDIT.md are computed here, so
the next audit measures the same thing the same way:

- noodle index: the share of the code that sits in functions too tangled to hold in one's head
  (more than 15 paths, or more than 80 lines). 0 % is no spaghetti at all.
- silence: broad `except Exception` blocks that neither log, raise, return nor record anything:
  a failure nobody will ever hear about.
- cost of change: for each file, commits in the last 60 days x its paths, over 1000: where the
  next bug will most likely be, and where splitting a file pays first.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_PATHS, MAX_LINES = 15, 80
BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.Assert, ast.comprehension,
            ast.match_case)
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def own_nodes(func: ast.AST):
    """The nodes of a function, without those of the functions inside it."""
    todo = list(ast.iter_child_nodes(func))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (*FUNCS, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(node))


def paths(func: ast.AST) -> int:
    """McCabe's number, near enough: 1 + each branch and each extra and/or."""
    n = 1
    for node in own_nodes(func):
        n += isinstance(node, BRANCHES)
        if isinstance(node, ast.BoolOp):
            n += len(node.values) - 1
    return n


def silent(handler: ast.ExceptHandler) -> bool:
    """A broad except whose block only passes or continues."""
    names = [handler.type] if not isinstance(handler.type, ast.Tuple) else handler.type.elts
    broad = handler.type is None or any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException") for n in names)
    return broad and all(isinstance(s, (ast.Pass, ast.Continue)) for s in handler.body)


def measure(root: Path = ROOT) -> dict:
    functions, files, silences = [], {}, []
    for path in sorted((root / "city").rglob("*.py")):
        name = str(path.relative_to(root))
        text = path.read_text()
        tree = ast.parse(text)
        total = 0
        for node in ast.walk(tree):
            if isinstance(node, FUNCS):
                n = paths(node)
                total += n
                functions.append({"name": node.name, "file": name, "line": node.lineno, "paths": n,
                                  "lines": node.end_lineno - node.lineno + 1})
            elif isinstance(node, ast.ExceptHandler) and silent(node):
                silences.append(f"{name}:{node.lineno}")
        files[name] = {"lines": len(text.splitlines()), "paths": total}
    tangled = [f for f in functions if f["paths"] > MAX_PATHS or f["lines"] > MAX_LINES]
    lines = sum(f["lines"] for f in files.values())
    return {"files": files, "functions": functions, "tangled": tangled, "silent": silences, "lines": lines,
            "noodle": 100 * sum(f["lines"] for f in tangled) / lines}


def churn(root: Path = ROOT, days: int = 60) -> dict[str, int]:
    out = subprocess.run(["git", "-C", str(root), "log", f"--since={days} days ago", "--name-only", "--format="],
                         capture_output=True, text=True, check=False).stdout
    count: dict[str, int] = {}
    for line in out.split():
        count[line] = count.get(line, 0) + 1
    return count


def main() -> int:
    m = measure()
    commits = churn()
    cost = sorted(((commits.get(f, 0) * v["paths"] / 1000, f) for f, v in m["files"].items()), reverse=True)
    if "--json" in sys.argv:
        print(json.dumps({**m, "cost_of_change": cost[:30]}, indent=1))
        return 0
    print(f"{m['lines']} lines, {len(m['functions'])} functions in {len(m['files'])} files")
    print(f"noodle index: {m['noodle']:.1f} % ({len(m['tangled'])} functions over {MAX_PATHS} paths or {MAX_LINES} lines)")
    print(f"silent failures: {len(m['silent'])}: {', '.join(m['silent']) or 'none'}")
    print("most tangled:")
    for f in sorted(m["tangled"], key=lambda f: -f["paths"])[:12]:
        print(f"  {f['paths']:4} paths {f['lines']:4} lines  {f['file']}:{f['line']} {f['name']}")
    print("biggest files:")
    for name, v in sorted(m["files"].items(), key=lambda kv: -kv[1]["lines"])[:8]:
        print(f"  {v['lines']:5} lines  {name}")
    print("cost of change (commits in 60 days x paths / 1000):")
    for value, name in cost[:10]:
        print(f"  {value:6.1f}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
