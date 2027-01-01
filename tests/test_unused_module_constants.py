"""Module-level constants in nodehq must be referenced somewhere besides their definition."""

import ast
from collections import Counter
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "build", "dist", "proof", "__pycache__"}
TEXT_SUFFIXES = {".py", ".js", ".mjs", ".html", ".css", ".md", ".sh", ".toml", ".swift", ".json",
                 ".yml", ".yaml", ".txt", ".webmanifest"}


def _repo_files():
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if path.is_file() and path.suffix in TEXT_SUFFIXES:
            yield path


def _module_constants(tree):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and not target.id.startswith("__"):
                yield node.lineno, target.id


def test_module_level_constants_are_referenced():
    blob = "\n".join(path.read_text(errors="ignore") for path in _repo_files())
    # Count whole words once, keeping the same Unicode boundaries as the lookarounds.
    counts = Counter(re.findall(r"\w+", blob))
    unused = []
    for path in sorted((ROOT / "nodehq").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for lineno, name in _module_constants(tree):
            mentions = counts[name]
            # A valid Python identifier can contain non-word combining marks.
            if not re.fullmatch(r"\w+", name):
                mentions = len(re.findall(r"(?<!\w)" + re.escape(name) + r"(?!\w)", blob))
            if mentions <= 1:
                unused.append(f"{path.relative_to(ROOT).as_posix()}:{lineno} {name}")
    assert unused == [], "module-level constants nothing references:\n" + "\n".join(unused)
