"""Imported names must be used in the module that imports them."""

import ast
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("nodehq", "tests", "docker", "scripts")
SOURCE_FILES = ("app.py", "main.py")


def _sources():
    for name in SOURCE_DIRS:
        yield from sorted((ROOT / name).rglob("*.py"))
    for name in SOURCE_FILES:
        yield ROOT / name


def _unused_imports(path):
    tree = ast.parse(path.read_text())
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    strings = [node.value for node in ast.walk(tree)
               if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    unused = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases = [(alias, alias.asname or alias.name.split(".")[0]) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
            aliases = [(alias, alias.asname or alias.name) for alias in node.names if alias.name != "*"]
        else:
            continue
        for alias, bound in aliases:
            # `from x import name as name` is the explicit re-export form.
            if alias.asname == alias.name or bound in used:
                continue
            if any(re.search(r"(?<!\w)" + re.escape(bound) + r"(?!\w)", text) for text in strings):
                continue
            unused.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno} {bound}")
    return unused


def test_imports_are_used():
    unused = [item for path in _sources() for item in _unused_imports(path)]
    assert unused == [], "unused imports:\n" + "\n".join(unused)
