"""Check the public bug ledger against collected pytest cases and registered scenarios."""

import ast
import asyncio
import os
import re
import runpy
import subprocess
import sys
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from _pytest.skipping import evaluate_skip_marks, evaluate_xfail_marks
from fastapi.testclient import TestClient

from nodehq import __version__
from nodehq.config import Settings, load_settings
from nodehq.init_wizard import dotenv_line
from nodehq.main import create_app
from nodehq.services.local_ai import LocalAITelemetryService


ROOT = Path(__file__).resolve().parents[1]
HEADER = "| ID | Date | Symptom | Root cause | Fix | Regression test |\n|---|---|---|---|---|---|"
OPEN_HEADER = "## Open bugs\n\n" + HEADER.replace("Fix | Regression test", "Reported in | Reproducer")


def collect_guards(root: Path) -> dict[tuple[Path, str], set[str]]:
    """Collect the entire suite even when the outer pytest invocation targets just the ledger."""
    guards: dict[tuple[Path, str], set[str]] = {}

    class Inventory:
        def pytest_collection_finish(self, session: pytest.Session) -> None:
            for item in session.items:
                if not isinstance(item, pytest.Function) or item.cls is not None:
                    continue
                key = item.path, item.originalname or item.name
                statuses = guards.setdefault(key, set())
                if evaluate_skip_marks(item):
                    statuses.add("disabled")
                elif expected := evaluate_xfail_marks(item):
                    statuses.add("open" if expected.run and expected.strict else "disabled")
                else:
                    statuses.add("fixed")

    args = [str(root / "tests"), "--collect-only", "--import-mode=importlib", "-p", "no:cacheprovider"]
    if root != ROOT:
        # Give each synthetic module its own import name.
        args.append(f"--rootdir={root.parent}")
    status = pytest.main(args, plugins=[Inventory()])
    assert status in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED), "pytest collection failed"
    return guards


def masked(source: str) -> str:
    # Route globs contain slash-star. Strip strings and comments together.
    return re.sub(
        r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""",
        " ", source, flags=re.S,
    )


def browser_guards(path: Path) -> set[str]:
    """Follow the runner's withServer registrations and awaited scenario calls."""
    runner = path.with_name("verify.mjs")

    def executable(source: str) -> str:
        # Ignore nested blocks hidden behind a literal false condition.
        code = masked(source)
        condition = r"\bif\s*\(\s*(?:false|0)\s*\)\s*"
        code = re.sub(condition + r"await [^;]+;", " ", code)
        for match in reversed(list(re.finditer(condition + r"\{", code))):
            depth = 1
            for closing in re.finditer(r"[{}]", code[match.end():]):
                depth += 1 if closing[0] == "{" else -1
                if not depth:
                    code = code[:match.start()] + code[match.end() + closing.end():]
                    break
        return code

    source = runner.read_text()
    entry = executable(source)
    server = re.search(r"^async function withServer\(mode, (\w+)\) \{(.*?)^\}", entry, re.M | re.S)
    if not server or not re.search(rf"^ +await {server[1]}\(url\);?\s*$", server[2], re.M):
        return set()
    registered = set(re.findall(r"^  await withServer\( *, (?:url => )?(verify\w+)[(,)]", entry, re.M))
    functions: dict[str, set[str]] = {}
    local: set[str] = set()
    exports: set[str] = set()
    for module in {runner, path}:
        code = executable(module.read_text())
        for match in re.finditer(r"^(export )?async function (verify\w+)\([^\n]*\) \{(.*?)^\}", code, re.M | re.S):
            exported, name, body = match.groups()
            functions[name] = set(re.findall(r"^ +await (verify\w+)\(", body, re.M))
            if module == path:
                local.add(name)
                if exported:
                    exports.add(name)
    if path != runner:
        imports = re.findall(r"""^import \{([^}]+)\} from ["']\./""" + re.escape(path.name) + r"""["']""", source, re.M)
        imported = {name.strip() for group in imports for name in group.split(",")}
        unavailable = local - (imported & exports)
        for name in functions.keys() - local:
            functions[name] -= unavailable
        registered -= unavailable
    reached = set()
    while registered:
        name = registered.pop()
        if name in functions and name not in reached:
            reached.add(name)
            registered.update(functions[name])
    return reached & local


def node_guards(path: Path) -> set[str]:
    """Find enabled Node tests registered at module level or in nonempty array loops."""
    root = path.parents[1]
    runner = root / "scripts/test.sh"
    relative = path.relative_to(root).as_posix()
    if not runner.is_file() or f"node --test {relative}" not in runner.read_text(encoding="utf-8").splitlines():
        return set()
    source = path.read_text(encoding="utf-8")
    if not re.search(r"""^import\s+test\s+from\s+["']node:test["'];?[ \t]*$""", source, re.M):
        return set()

    # Keep offsets so the original loop arrays can still be inspected.
    chars = list(source)
    i = 0
    while i < len(source):
        start = i
        c = source[i]
        if source.startswith("//", i):
            end = source.find("\n", i)
            i = len(source) if end < 0 else end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            i = len(source) if end < 0 else end + 2
        elif c in "\"'`":
            i += 1
            while i < len(source):
                if source[i] == "\\":
                    i += 2
                elif source[i] == c:
                    i += 1
                    break
                else:
                    i += 1
        elif c == "/":
            previous = "".join(chars[max(0, i - 80):i]).rstrip()
            if not previous or previous[-1] in "=(:,[!&|?{};" or re.search(r"\breturn$", previous):
                i += 1
                in_class = False
                while i < len(source) and source[i] != "\n":
                    if source[i] == "\\":
                        i += 2
                        continue
                    if source[i] == "[":
                        in_class = True
                    elif source[i] == "]":
                        in_class = False
                    elif source[i] == "/" and not in_class:
                        i += 1
                        break
                    i += 1
            else:
                i += 1
                continue
        else:
            i += 1
            continue
        i = min(i, len(source))
        for j in range(start, i):
            if chars[j] != "\n":
                chars[j] = " "
    code = "".join(chars)

    pairs: dict[int, int] = {}
    stack: list[int] = []
    for i, c in enumerate(code):
        if c in "([{":
            stack.append(i)
        elif c in ")]}" and stack:
            pairs[stack.pop()] = i

    registered: dict[str, bool] = {}

    def skip_space(pos: int, end: int) -> int:
        while pos < end and code[pos].isspace():
            pos += 1
        return pos

    def skip_statement(pos: int, end: int) -> int:
        control = re.match(r"(?:if|for|while|with)\b", code[pos:end])
        if control:
            opening = skip_space(pos + control.end(), end)
            while opening < end and code[opening] not in "({" and code[opening] != "\n":
                opening += 1
            if opening < end and code[opening] == "(" and opening in pairs:
                body = skip_space(pairs[opening] + 1, end)
                if body >= end:
                    return end
                after = skip_statement(body, end)
                following = skip_space(after, end)
                if re.match(r"else\b", code[following:end]):
                    after = skip_statement(skip_space(following + 4, end), end)
                return max(after, pos + 1)
        j = pos
        while j < end:
            c = code[j]
            if c in "([{":
                if j not in pairs:
                    return end
                j = pairs[j] + 1
                continue
            if c in ";\n":
                return j + 1
            j += 1
        return end

    def walk(start: int, end: int) -> None:
        pos = start
        while pos < end:
            pos = skip_space(pos, end)
            if pos >= end:
                break
            if code[pos] == ";":
                pos += 1
                continue
            call = re.match(r"test(?:\.(skip|todo))?\s*\(", code[pos:end])
            if call:
                opening = pos + call.end() - 1
                closing = pairs.get(opening)
                if closing is None or closing >= end:
                    return
                cuts = [opening]
                j = opening + 1
                while j < closing:
                    if code[j] in "([{" and j in pairs:
                        j = pairs[j] + 1
                        continue
                    if code[j] == ",":
                        cuts.append(j)
                    j += 1
                cuts.append(closing)
                args = [code[a + 1:b].strip() for a, b in zip(cuts, cuts[1:])]
                body = code[opening + 1:closing]
                for a, b in zip(cuts, cuts[1:]):
                    callback = re.match(r"\s*(?:async\s+)?function\s+(\w+)\s*\(", code[a + 1:b])
                    if callback:
                        name = callback.group(1)
                        disabled = bool(call.group(1))
                        disabled |= any(re.search(r"\b(?:skip|todo)\b", arg) or not arg.startswith("{")
                                        for arg in args[1:-1] if arg and not re.match(r"(?:async\s+)?function\b", arg))
                        disabled |= bool(re.search(r"\.\s*(?:skip|todo)\s*\(", body))
                        registered[name] = registered.get(name, True) and not disabled
                pos = closing + 1
                continue
            loop = re.match(r"for\s*\(\s*(?:const|let)\s+\w+\s+of\s+(\[[^\[\]]*\])\s*\)\s*\{", code[pos:end])
            if loop:
                opening = pos + loop.end() - 1
                closing = pairs.get(opening)
                if closing is None or closing >= end:
                    return
                array_start = pos + loop.start(1)
                array_end = pos + loop.end(1)
                original = source[array_start:array_end]
                without_comments = re.sub(r"/\*.*?\*/|//[^\n]*", "", original, flags=re.S)
                if any(c.strip() and c != "," for c in without_comments[1:-1]):
                    before_return = code[opening + 1:closing]
                    # A loop that exits early cannot guarantee that every registration runs.
                    if not re.match(r"\s*(?:continue|break|return)\b", before_return):
                        walk(opening + 1, closing)
                pos = closing + 1
                continue
            if re.match(r"(?:return|throw)\b", code[pos:end]):
                return
            pos = max(skip_statement(pos, end), pos + 1)

    walk(0, len(code))
    return {name for name, enabled in registered.items() if name and enabled}


def declared_tests(path: Path) -> set[str]:
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        tree = ast.parse(source)
        if path.name == "smoke-wheel.py":
            if not re.search(r'^if __name__ == "__main__":\s+main\(\)', source, re.M):
                return set()
            return {node.name for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main"}
        return {node.name for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test_")
                and not any(isinstance(call, ast.Call) and ast.unparse(call.func) in {"pytest.skip", "pytest.xfail"}
                            for call in ast.walk(node))}
    if path.suffix == ".mjs":
        if path.name.endswith(".test.mjs") and path.parent.name == "tests":
            return node_guards(path)
        return browser_guards(path)
    code = masked(source)
    # SwiftPM lists disabled tests too. Check the traits in the source as well.
    code = re.sub(r"^\s*#if\s+false\b.*?^\s*#(?:else|endif)\b", "", code, flags=re.M | re.S)
    disabled = re.compile(r"\.(?:disabled\b|enabled\s*\(\s*if\s*:\s*false\b)")
    suites = re.findall(r"^\s*@Suite\s*\((.*?)\)\s*(?=@|\w)", code, re.M | re.S)
    if any(disabled.search(traits) for traits in suites):
        return set()
    return {name for traits, name in re.findall(r'^\s*@Test(\(.*?\))?\s+func (\w+)\s*\(', code, re.M | re.S)
            if not disabled.search(traits)}


def check_ledger(text: str, root: Path, swift_tests: set[str] | None = None) -> None:
    intro, header, table = text.partition(HEADER)
    assert header and table.strip(), "missing header or zero entries"
    assert "|" not in intro, "row outside the ledger"
    ids: set[str] = set()
    files: dict[Path, set[str]] = {}
    python_refs = []
    fixed, separator, opened = table.partition(OPEN_HEADER)
    assert fixed.strip() and (not separator or opened.strip()), "empty bug table"
    rows = [(line, "fixed") for line in fixed.strip().splitlines()]
    rows.extend((line, "open") for line in opened.strip().splitlines())
    for line, state in rows:
        cells = [s.strip() for s in line.split("|")]
        assert len(cells) == 8 and not cells[0] and not cells[-1], f"malformed row: {line}"
        assert all(cells[1:-1]), f"missing field: {line}"
        _, bug, day, _, _, fix, references, _ = cells
        assert re.fullmatch(r"BUG-(?:\d{3}|[1-9]\d{3,})", bug) and bug != "BUG-000", bug
        assert bug not in ids, f"duplicate ID: {bug}"
        ids.add(bug)
        try:
            assert date.fromisoformat(day).isoformat() == day, bug
        except ValueError:
            raise AssertionError(f"{bug}: invalid date {day}") from None
        prs = fix.split(", ") if state == "fixed" else [fix]
        valid = all(re.fullmatch(r"#[1-9][0-9]*", pr) for pr in prs)
        assert valid and len(prs) == len(set(prs)), f"{bug}: invalid PR {fix}"
        refs = references.split(", ")
        assert len(refs) == len(set(refs)), f"{bug}: duplicate test reference"
        for ref in refs:
            match = re.fullmatch(
                r"`(scripts/smoke-wheel\.py|tests/test_\w+\.py|tests/e2e/[\w-]+\.mjs|tests/[\w-]+\.test\.mjs|"
                r"companion/macos-notch/Tests/\w+/\w+\.swift)::(\w+)`", ref,
            )
            assert match, f"{bug}: invalid test reference {ref}"
            file, name = match.groups()
            path = root / file
            assert path.is_file(), f"{bug}: missing file {file}"
            if path not in files:
                files[path] = declared_tests(path)
            assert name in files[path], f"{bug}: missing test {file}::{name}"
            if path.suffix == ".swift" and swift_tests is not None:
                # Companion suites use the source file stem as their type name.
                spec = f"{path.parent.name}.{path.stem}/{name}()"
                assert spec in swift_tests, f"{bug}: SwiftPM did not discover {spec}"
            if file.startswith("tests/") and file.endswith(".py"):
                python_refs.append((bug, path, name, state))
            else:
                assert state == "fixed", f"{bug}: open bugs require a strict pytest expected failure"

    if python_refs:
        guards = collect_guards(root)
        for bug, path, name, state in python_refs:
            assert guards.get((path, name)) == {state}, (
                f"{bug}: uncollected or disabled test or wrong status for {path.name}::{name}"
            )


@pytest.fixture(scope="module")
def swift_inventory() -> set[str] | None:
    # Use the job that already builds the companion. Other hosts need no Swift toolchain.
    if sys.platform != "darwin" or sys.version_info[:2] != (3, 12) or os.getenv("GITHUB_ACTIONS") != "true":
        return None
    output = subprocess.check_output(
        ["swift", "test", "--package-path", "companion/macos-notch", "-j", "1", "list"],
        cwd=ROOT, text=True,
    )
    return set(output.splitlines())


def test_bug_ledger(swift_inventory: set[str] | None) -> None:
    check_ledger((ROOT / "docs/BUG_LEDGER.md").read_text(encoding="utf-8"), ROOT, swift_inventory)


def sample(ref: str = "`tests/test_example.py::test_save`") -> str:
    return f"{HEADER}\n| BUG-001 | 2026-12-27 | Save failed. | Wrong path. | #5 | {ref} |"


@pytest.mark.parametrize(("ref", "reason"), [
    ("", "missing field"),
    ("none", "invalid test"),
    ("`tests/test_missing.py::test_save`", "missing file"),
    ("`tests/test_example.py::`", "invalid test"),
    ("`tests/test_example.py::test_sav`", "missing test"),
    ("`tests/test_example.py::test_save`, `tests/test_example.py::test_gone`", "missing test"),
    ("`tests/test_other.py::test_save`", "missing test"),
    ("pending #15 `tests/test_example.py::test_save`", "invalid test"),
    ("pending #14 `tests/test_missing.py::test_save`", "invalid test"),
])
def test_rejects_bad_references(tmp_path: Path, ref: str, reason: str) -> None:
    folder = tmp_path / "tests"
    folder.mkdir()
    (folder / "test_example.py").write_text("def test_save(): pass")
    (folder / "test_other.py").write_text("# def test_save(): pass\ndef helper():\n    def test_save(): pass")
    with pytest.raises(AssertionError, match=reason):
        check_ledger(sample(ref), tmp_path)


@pytest.fixture(scope="module")
def example_ledger_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("example_ledger")
    (root / "tests").mkdir()
    (root / "tests/test_example.py").write_text("def test_save(): pass")
    check_ledger(sample(), root)
    return root


def test_ledger_records_original_and_followup_fixes(example_ledger_root: Path) -> None:
    check_ledger(sample().replace("#5", "#5, #18"), example_ledger_root)
    for invalid in ("#5,", "#5, pending", "#5, #5", "#5, #0"):
        with pytest.raises(AssertionError, match="invalid PR"):
            check_ledger(sample().replace("#5", invalid), example_ledger_root)
    opened = sample().replace("#5", "#5, #18").splitlines()[-1]
    open_ledger = (
        sample().replace("BUG-001", "BUG-002") + chr(10) * 2 + OPEN_HEADER + chr(10) + opened
    )
    with pytest.raises(AssertionError, match="invalid PR"):
        check_ledger(open_ledger, example_ledger_root)

    rows = {}
    for line in (ROOT / "docs/BUG_LEDGER.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("| BUG-"):
            cells = [c.strip() for c in line.split("|")]
            rows[cells[1]] = cells[5]
    for bug, original in {
        "BUG-031": "#6", "BUG-033": "#6", "BUG-035": "#6",
        "BUG-078": "#14", "BUG-106": "#5", "BUG-107": "#5",
    }.items():
        assert rows[bug].split(", ") == [original, "#18"], bug


@pytest.mark.parametrize("broken", [
    HEADER, sample() + "\nbroken row", sample().replace("BUG-001", "001"),
    sample().replace("Wrong path.", ""), sample().replace("12-27", "02-30"),
    sample().replace("#5", "TBD"), sample() + "\n" + sample().splitlines()[-1],
])
def test_rejects_bad_ledger(example_ledger_root: Path, broken: str) -> None:
    with pytest.raises(AssertionError):
        check_ledger(broken, example_ledger_root)


@pytest.mark.parametrize(("file", "declaration", "name"), [
    ("tests/e2e/example.mjs", "export async function verifySave(page) {}", "verifySave"),
    ("companion/macos-notch/Tests/Example/Save.swift", '@Test("Save")\nfunc save() {}', "save"),
])
def test_exact_scenario_names(tmp_path: Path, file: str, declaration: str, name: str) -> None:
    path = tmp_path / file
    path.parent.mkdir(parents=True)
    ledger = sample(f"`{file}::{name}`")
    if file.endswith(".mjs"):
        path.with_name("verify.mjs").write_text(
            'import { verifySave } from "./example.mjs";\n'
            'async function withServer(mode, check) {\n  await check(url);\n}\n'
            '  await withServer("demo", verifySave);'
        )
        declaration = declaration.replace("{}", "{\n}")
    path.write_text('const glob = "**/api/*";\n' + declaration + '\n// */' if file.endswith(".mjs") else declaration)
    check_ledger(ledger, tmp_path)
    path.write_text(f"/* {declaration} */\n" + declaration.replace(name, name + "Old"))
    with pytest.raises(AssertionError, match="missing test"):
        check_ledger(ledger, tmp_path)


def test_rejects_uncollected_and_disabled_guards(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_sample.py").write_text("""
import pytest

@pytest.fixture
def test_fixture(): pass

@pytest.mark.skip(reason="disabled")
def test_skipped(): pass

@pytest.mark.skipif(True, reason="disabled")
def test_condition(): pass

@pytest.mark.xfail(strict=True)
def test_expected(): pass

def test_hidden(): pass
test_hidden.__test__ = False
""")
    for name in ("fixture", "skipped", "condition", "expected", "hidden"):
        with pytest.raises(AssertionError, match="uncollected or disabled"):
            check_ledger(sample(f"`tests/test_sample.py::test_{name}`"), tmp_path)


@pytest.mark.parametrize("marker", ["skip", "xfail(strict=True)", "xfail(strict=False)", "xfail(run=False)"])
@pytest.mark.parametrize("disabled_first", [True, False])
def test_rejects_partly_disabled_guards(tmp_path: Path, marker: str, disabled_first: bool) -> None:
    cases = [f"pytest.param(1, marks=pytest.mark.{marker})", "2"]
    if not disabled_first:
        cases.reverse()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_example.py").write_text(
        "import pytest\n"
        f"@pytest.mark.parametrize('value', [{', '.join(cases)}])\n"
        "def test_save(value): assert value\n"
    )
    with pytest.raises(AssertionError, match="uncollected or disabled"):
        check_ledger(sample(), tmp_path)


def test_tmux_guard_collects_without_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Import a fresh copy so a developer with tmux still exercises the macOS CI case.
    file = "tests/test_terminal_and_screen.py"
    path = tmp_path / file
    path.parent.mkdir()
    path.write_text((ROOT / file).read_text())
    monkeypatch.setenv("PATH", str(tmp_path))
    check_ledger(sample(f"`{file}::test_real_tmux_immediate_and_delayed_output`"), tmp_path)


@pytest.mark.parametrize("module", ["regressions", "job-controls"])
def test_rejects_uninvoked_scenario(tmp_path: Path, module: str) -> None:
    folder = tmp_path / "tests/e2e"
    folder.mkdir(parents=True)
    (folder / "verify.mjs").write_text(
        f'import {{ verifyLive }} from "./{module}.mjs";\n'
        'async function withServer(mode, check) {\n  await check(url);\n}\n'
        '  await withServer("live", url => verifyLive(url));'
    )
    scenarios = folder / f"{module}.mjs"
    source = """export async function verifyLive(page) {
  await verifyClipboard(page);
}
async function verifyClipboard(page) {
}
"""
    ref = sample(f"`tests/e2e/{module}.mjs::verifyClipboard`")
    scenarios.write_text(source)
    check_ledger(ref, tmp_path)
    runner = folder / "verify.mjs"
    original = runner.read_text()
    for call in ("await withServer", "await check(url)"):
        runner.write_text(original.replace(call, "// " + call))
        with pytest.raises(AssertionError, match="missing test"):
            check_ledger(ref, tmp_path)
    runner.write_text(original)
    call = "await verifyClipboard(page);"
    for replacement in ("// " + call, "if (false) {\n    " + call + "\n  }", "if (false)\n    " + call):
        scenarios.write_text(source.replace(call, replacement))
        with pytest.raises(AssertionError, match="missing test"):
            check_ledger(ref, tmp_path)


def test_node_ledger_guards_require_enabled_registered_tests(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts").mkdir()
    file = "tests/helper-example.test.mjs"
    path = tmp_path / file
    runner = tmp_path / "scripts/test.sh"
    runner.write_text(f"node --test {file}\n")
    header = 'import test from "node:test";\n'
    active = 'test("save", async function save(t) {});\n'
    ledger = sample(f"`{file}::save`")
    path.write_text(header + active)
    check_ledger(ledger, tmp_path)
    path.write_text(header + "for (const item of [1, 2]) {\n" + active + "}\n")
    check_ledger(ledger, tmp_path)

    disabled = [
        header + "/*\n" + active + "*/\n",
        header + "function unused() {\n" + active + "}\n",
        header + active.replace("function save", "function saveOld"),
        header + active.replace("async function", "{skip: true}, async function"),
        header + active.replace("async function", "{todo: true}, async function"),
        header + active.replace("test(", "test.skip("),
        header + active.replace("(t) {}", "(t) { t.skip(); }"),
        header + "if (false) {\n" + active + "}\n",
        header + active + active.replace("async function", "{skip: true}, async function"),
    ]
    for source in disabled:
        path.write_text(source)
        with pytest.raises(AssertionError, match="missing test"):
            check_ledger(ledger, tmp_path)
    path.write_text(header + active)
    runner.write_text(f"# node --test {file}\n")
    with pytest.raises(AssertionError, match="missing test"):
        check_ledger(ledger, tmp_path)


def test_rejects_disabled_or_undiscovered_swift_tests(tmp_path: Path) -> None:
    file = "companion/macos-notch/Tests/Example/SettingsTests.swift"
    path = tmp_path / file
    path.parent.mkdir(parents=True)
    ref = sample(f"`{file}::save`")
    source = "struct SettingsTests {\n    @Test\n    func save() {}\n}\n"
    path.write_text(source)
    check_ledger(ref, tmp_path, {"Example.SettingsTests/save()"})
    with pytest.raises(AssertionError, match="did not discover"):
        check_ledger(ref, tmp_path, {"Example.OtherTests/save()"})
    for mutation in ("#if false\n" + source + "#endif", "@Suite(.disabled())\n" + source,
                     "@Suite(.enabled(if: false))\n" + source, source.replace("@Test", "@Test(.disabled())")):
        path.write_text(mutation)
        with pytest.raises(AssertionError, match="missing test"):
            check_ledger(ref, tmp_path)


# Focused guards for historical gaps on main.
STATIC = ROOT / "nodehq/static"
COMPANION = ROOT / "companion/macos-notch/Sources/nodehq-notch"


def test_companion_token_example_uses_https() -> None:
    guide = (ROOT / "companion/macos-notch/README.md").read_text()
    examples = [block for block in re.findall(r"^```\w*\n(.*?)^```", guide, re.M | re.S)
                if "NODEHQ_API_TOKEN=" in block]
    assert examples
    for block in examples:
        urls = re.findall(r"""NODEHQ_URL=["']?([^\s"'\\]+)""", block)
        assert urls and all(url.startswith("https://") for url in urls)


def test_browser_retry_evidence() -> None:
    scenarios = masked((ROOT / "tests/e2e/regressions.mjs").read_text())
    feedback = scenarios.split("async function verifyFeedback(", 1)[1].split("\n}", 1)[0]
    assert "assert.ok(wake.ok())" in feedback
    assert "assert.equal((await wake.json()).ok, true)" in feedback
    transfers = scenarios.split("async function verifyTransfers(", 1)[1].split("\n}", 1)[0]
    assert "assert.equal(failed.response.status(), 503)" in transfers
    assert "assert.equal(retried.id, failed.id)" in transfers
    assert "assert.ok(retried.response.ok())" in transfers


def test_companion_guide_link() -> None:
    guide = "companion/macos-notch/README.md"
    assert f"]({guide})" in (ROOT / "README.md").read_text() and (ROOT / guide).is_file()


def test_dashboard_assets_have_no_merge_markers() -> None:
    for file in ("app.js", "styles.css"):
        assert not re.search(r"^(?:<{7}|={7}|>{7})(?: |$)", (STATIC / file).read_text(), re.M), file


def test_ci_exercises_platform_guards() -> None:
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert re.search(r"^ +run: swift test --package-path companion/macos-notch\s*$", workflow, re.M)
    assert re.search(r"^ +run: command -v tmux\b.*install -y tmux\)", workflow, re.M)


def test_favicon_documentation_matches_response(client: TestClient) -> None:
    favicon = client.get("/favicon.ico")
    assert favicon.headers["content-type"] == "image/png"
    assert favicon.content == (STATIC / "icon-192.png").read_bytes()
    artwork = (ROOT / "ASSETS.md").read_text()
    description, = (line for line in artwork.splitlines() if "favicon" in line.lower())
    assert re.search(r"favicon\b.*icon-192\.png.*\bPNG\b", description)
    assert not re.search(r"favicon\b.*\bSVG\b", description)


def test_logo_decode_precedes_dimension_check() -> None:
    runner = masked((ROOT / "tests/e2e/verify.mjs").read_text())
    demo = runner.split("async function verifyDemo(", 1)[1].split("\n}", 1)[0]
    before_width, width, _ = demo.partition("img.naturalWidth")
    assert width and "await logo.evaluate(img => img.decode())" in before_width


def test_upload_handles_non_json_errors() -> None:
    js = (STATIC / "app.js").read_text()
    for response in ("initRes", "doneRes"):
        assert f"await {response}.json().catch(" in js


def test_generation_subtitle_fallbacks() -> None:
    js = (STATIC / "app.js").read_text()
    lines = re.findall(r'qs\("side-prompt-tps"\).textContent = (.*?);', js)
    assert "perf.prompt_tps" in lines[0] and "perf.peak_tps" in lines[1] and lines[2] == "model.name"


@pytest.fixture
def measured() -> LocalAITelemetryService:
    service = LocalAITelemetryService("http://example.invalid")
    service.record_speedtest({"model": "one", "avg_tps": 4, "draft_accept_pct": 25})
    return service


def test_idle_readings_stop_at_model_change(measured: LocalAITelemetryService) -> None:
    def speed(name: str) -> float | None:
        snap = measured.build_live_snapshot({}, {"model_path": name}, [], "", host_telemetry={})
        return snap["performance"]["gen_tps"]

    assert speed("one") == 4
    assert speed("two") is None
    assert speed("one") is None


@pytest.mark.parametrize("path", [None, "first/model.gguf"])
def test_prefill_requires_the_same_model_path(measured: LocalAITelemetryService, path: str | None) -> None:
    def idle(model_path: str) -> dict:
        return measured.build_live_snapshot({}, {"model_path": model_path}, [], "", host_telemetry={})

    idle("one")
    props = {"model_path": path} if path else None
    busy = measured.build_live_snapshot({}, props, [{"is_processing": True}],
                                        "llamacpp:prompt_tokens_seconds 80", host_telemetry={})
    assert busy["performance"]["prompt_tps"] == 80
    if path:
        assert idle(path)["performance"]["prompt_tps"] == 80
    other = idle("second/model.gguf")
    assert other["model"]["name"] == "model.gguf"
    assert other["performance"]["prompt_tps"] is None
    assert other["performance"].get("metrics_sources") is None

    # A basename alone cannot confirm the path, even after an identified poll.
    measured.record_speedtest({"model": "model.gguf", "avg_tps": 6})
    assert idle("second/model.gguf")["performance"]["gen_tps"] is None
    measured.record_speedtest({"model": "second/model.gguf", "avg_tps": 6})
    assert idle("second/model.gguf")["performance"]["gen_tps"] == 6
    assert idle("first/model.gguf")["performance"]["gen_tps"] is None


def test_partial_poll_preserves_measurements(measured: LocalAITelemetryService) -> None:
    props = {"model_path": "one"}
    measured.build_live_snapshot({}, props, [{"is_processing": True}],
                                 "llamacpp:predicted_tokens_seconds 8", host_telemetry={})
    idle = measured.build_live_snapshot({}, props, [], "", host_telemetry={})["performance"]
    assert idle["gen_tps"] == 8 and idle["draft_accept_pct"] == 25


def test_average_is_not_a_peak(measured: LocalAITelemetryService) -> None:
    idle = measured.build_live_snapshot({}, {"model_path": "one"}, [], "", host_telemetry={})
    assert idle["performance"]["gen_tps"] == 4
    assert idle["performance"].get("peak_tps") is None

    counters = "llamacpp:predicted_tokens_total 4000\nllamacpp:predicted_tokens_seconds_total 100"
    props = {"model_path": "two"}
    busy = [{"is_processing": True}]
    live = measured.build_live_snapshot({}, props, busy, counters, host_telemetry={})
    assert live["performance"]["gen_tps"] == 40
    after = measured.build_live_snapshot({}, props, [], "", host_telemetry={})["performance"]
    assert after["gen_tps"] == 40
    assert after.get("peak_tps") is None
    assert after["metrics_sources"] == {"gen_tps": "cached"}

    measured.build_live_snapshot({}, props, busy, counters + "\nllamacpp:predicted_tokens_seconds 12", host_telemetry={})
    measured.build_live_snapshot({}, props, busy, counters, host_telemetry={})
    after = measured.build_live_snapshot({}, props, [], "", host_telemetry={})["performance"]
    assert after["peak_tps"] == 12
    assert after["metrics_sources"]["peak_tps"] == "cached"


@pytest.mark.anyio
async def test_active_name_requires_current_model(
    measured: LocalAITelemetryService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    measured.build_live_snapshot({}, {"model_path": "one"}, [], "", host_telemetry={})
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json={})))
    assert await measured.active_model_name() is None


@pytest.mark.parametrize("name", ["No model loaded", "llama-server model"])
def test_placeholder_is_not_a_model(client: TestClient, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setattr(client.app.state.local_ai, "active_model_name", AsyncMock(return_value=name))
    assert client.get("/api/local-ai/models").json()["models"] == []


def test_busy_slot_blocks_fallback(measured: LocalAITelemetryService) -> None:
    slots = [{"is_processing": True}, {}]
    snap = measured.build_live_snapshot({}, {"model_path": "one"}, slots, "", host_telemetry={})
    assert snap["performance"]["gen_tps"] is None


def test_settings_warning_binding() -> None:
    settings = (COMPANION / "SettingsPopoverView.swift").read_text()
    assert re.search(r'if store\.tokenOverCleartextRemote\s*\{\s*Text\("[^"]*unencrypted', settings)


def test_panel_screen_binding() -> None:
    controller = masked((COMPANION / "NotchPanelController.swift").read_text())
    selection = controller.split("static func activeScreenMetrics()", 1)[1]
    assert "NSScreen.main" not in selection
    assert "let flags = screens.map { $0.safeAreaInsets.top > 0 }" in selection
    assert re.search(r"if let index = NotchGeometry\.preferredScreenIndex\(notchFlags: flags\)[^{]*"
                     r"\{\s*screen = screens\[index\]", selection)
    assert "frame: screen.frame" in selection


def test_panel_mouse_passthrough_binding() -> None:
    controller = masked((COMPANION / "NotchPanelController.swift").read_text())
    show = controller.split("func show()", 1)[1].split("\n    }", 1)[0]
    assert "installMousePassthroughMonitors()" in show
    monitors, update = controller.split("private func updateMousePassthrough()", 1)
    for scope in ("Global", "Local"):
        assert re.search(rf"NSEvent.add{scope}MonitorForEvents\b[^}}]*self\?\.updateMousePassthrough\(\)", monitors)
    update = update.split("\n    }", 1)[0]
    assert "panel.frame.contains(mouse)" in update
    assert "let shell = NotchGeometry.visibleShellRect(" in update
    assert "let inside = NotchGeometry.shellContains(local, shell: shell," in update
    assert re.search(r"if panel\.ignoresMouseEvents == inside\s*\{\s*panel\.ignoresMouseEvents = !inside", update)
    assert "panel.ignoresMouseEvents = false" in update


def test_companion_reserves_status_width() -> None:
    view = (COMPANION / "NotchHUDView.swift").read_text()
    label = view.split("Text(device.statusLabel)", 1)[1].split("}", 1)[0]
    assert ".fixedSize(horizontal: true" in label and ".layoutPriority(1)" in label
    assert "ScrollView(.vertical, showsIndicators: false)" in view


def test_poll_slider_uses_config_range() -> None:
    settings = (COMPANION / "SettingsPopoverView.swift").read_text()
    assert "in: NotchConfig.minPollInterval...NotchConfig.maxPollInterval" in settings


def test_clipboard_respects_dark_themes() -> None:
    css = (STATIC / "styles.css").read_text()
    sheet = css.split("#clipboard-sheet {", 1)[1].split("}", 1)[0]
    assert "color-scheme: dark" in sheet and "--clip-ink: var(--text)" in sheet
    assert "body.theme-glacier #clipboard-sheet" in css


def test_setup_lookup_runs_off_event_loop(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def lookup() -> dict:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return {}

    status = Mock(side_effect=lookup)
    monkeypatch.setattr("nodehq.services.tailscale.read_status", status)
    monkeypatch.setattr("nodehq.main._direct_loopback_live_browser", lambda request, cfg: True)
    client = TestClient(create_app(settings), base_url="http://localhost")
    assert "NodeHQ is running" in client.get("/").text
    status.assert_called_once()


def test_readme_serve_ports_match() -> None:
    examples = re.findall(r"tailscale serve --bg [^`\n]+", (ROOT / "README.md").read_text())
    assert len(examples) >= 2
    for command in examples:
        assert _serve_ports_match(command), command
    # The helper uses raw TCP because the dashboard connects to numeric Tailscale addresses.
    assert any(command.startswith("tailscale serve --bg --tcp=") for command in examples)
    assert _serve_ports_match("tailscale serve --bg --tcp=8841 tcp://127.0.0.1:8841")
    assert not _serve_ports_match("tailscale serve --bg --tcp=8841 tcp://127.0.0.1:8842")
    assert not _serve_ports_match("tailscale serve --bg --https=8840 http://127.0.0.1:8842")
    assert not _serve_ports_match("tailscale serve --bg --tcp=8841 http://127.0.0.1:8841")


def _serve_ports_match(command: str) -> bool:
    match = re.fullmatch(
        r"tailscale serve --bg --(https|tcp)=(\d+) (https?|tcp)://[^ ]+:(\d+)", command
    )
    if not match:
        return False
    listener, port, target, target_port = match.groups()
    expected = "http" if listener == "https" else "tcp"
    return target == expected and port == target_port


def test_local_demo_documentation() -> None:
    readme = (ROOT / "README.md").read_text()
    paragraph = next(line for line in readme.splitlines() if "NODEHQ_ALLOW_NO_AUTH=1" in line
                     and "docker-compose.yml" in line)
    local, hosted = paragraph.split("For a strictly read-only demo", 1)
    assert "read-only" not in local
    assert "simulated" in local and "can still be changed" in local
    assert "NODEHQ_HOSTED_DEMO=1" in hosted
    compose = (ROOT / "docker-compose.yml").read_text()
    assert "read-only preview" not in compose
    assert compose.index("NODEHQ_DEVICES_FILE") < compose.index("simulated") < compose.index("NODEHQ_DEMO:")


def test_security_policy_names_released_series() -> None:
    # The policy may support an earlier minor release. It cannot name an unreleased one.
    policy = (ROOT / "SECURITY.md").read_text()
    match = re.search(r"NodeHQ (\d+)\.(\d+)\.x receives security fixes", policy)
    assert match
    major, minor = map(int, __version__.split(".")[:2])
    assert int(match[1]) == major and int(match[2]) <= minor


def test_ledger_check_commands() -> None:
    for guide in ("AGENTS.md", "CONTRIBUTING.md"):
        instructions = (ROOT / guide).read_text()
        if guide == "CONTRIBUTING.md":
            instructions = instructions.partition("## Pull requests\n")[2].split("\n## ", 1)[0]
        assert "`pytest -q tests/test_bug_ledger.py tests/test_no_private_data.py`" in instructions, guide
        assert "`REQUIRE_E2E=1 ./scripts/test.sh`" in instructions, guide


@pytest.mark.parametrize("quote", ['"', "'"])
def test_audit_environment_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quote: str) -> None:
    # Exercise the test itself from a disposable checkout, including its setup.
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("ISOLATION_SENTINEL", "unchanged")
    inventory = tmp_path / "inventory.json"
    inventory.write_text("{}")
    reader = Mock(return_value={})
    monkeypatch.setattr("nodehq.devices._read_devices", reader)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(inventory))
    original = os.environ
    file_root = os.environ["FILE_BROWSER_ROOT"]
    audit = runpy.run_path(str(ROOT / "tests/test_audit_edge_cases.py"))
    for port in ("9123", "invalid"):
        monkeypatch.setenv("NODEHQ_PORT", port)
        with monkeypatch.context() as isolated:
            audit["test_dotenv_comment_ending_in_value_quote"](isolated, tmp_path, quote)
            assert os.environ is original
            assert os.environ["FILE_BROWSER_ROOT"] == file_root
        with monkeypatch.context() as isolated:
            assert _wizard_root(tmp_path, isolated, "sample") == tmp_path / "sample"
        reader.assert_not_called()
        assert os.environ["NODEHQ_PORT"] == port
    assert not list(checkout.iterdir())
    assert os.environ is original
    assert os.environ["ISOLATION_SENTINEL"] == "unchanged"
    assert os.environ["FILE_BROWSER_ROOT"] == file_root


def _wizard_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str) -> Path:
    monkeypatch.chdir(tmp_path)
    audit = runpy.run_path(str(ROOT / "tests/test_audit_edge_cases.py"))
    audit["_clear_nodehq_env"](monkeypatch)
    monkeypatch.delenv("FILE_BROWSER_ROOT")
    config = tmp_path / "settings.txt"
    config.write_text(dotenv_line("FILE_BROWSER_ROOT", folder), encoding="utf-8")
    return load_settings(config).file_browser_root


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="A quoted hash can start a comment inside a wizard value")
def test_wizard_quote_before_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = 'Lab "fast" #2'
    assert _wizard_root(tmp_path, monkeypatch, folder) == tmp_path / folder


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="CI actions still use mutable version tags")
def test_ci_actions_pinned_to_commits() -> None:
    references = []
    for workflow in sorted((ROOT / '.github' / 'workflows').iterdir()):
        if workflow.suffix not in {'.yml', '.yaml'}:
            continue
        for line in workflow.read_text(encoding='utf-8').splitlines():
            text = line.strip()
            if text.startswith('- '):
                text = text[2:].strip()
            if text.startswith('uses:'):
                ref = text[5:].split()[0]
                if ref[0] in ("'", '\"'):
                    ref = ref[1:]
                while ref and ref[-1] in ("'", '\"'):
                    ref = ref[:-1]
                references.append(ref)
    assert references
    external = [ref for ref in references if not ref.startswith('./')]
    mutable = [ref for ref in external if not re.search(r'@[0-9a-f]{40}$', ref)]
    assert not mutable, f'CI actions are not pinned to full commit SHAs: {mutable}'


@pytest.mark.parametrize("case", [
    "test_dotenv_export_inline_comment_and_bom",
    "test_shell_demo_alias_wins_over_dotenv_default_off",
    "test_dotenv_quoted_values_with_trailing_comments",
])
@pytest.mark.parametrize("inherited", [False, True])
def test_parser_restores_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     case: str, inherited: bool) -> None:
    audit = runpy.run_path(str(ROOT / "tests/test_audit_edge_cases.py"))
    keys = ("NODEHQ_PORT", "NODEHQ_DEMO", "LOCAL_LLM_LABEL", "WINDOWS_AGENT_HOSTNAME")
    for key in keys:
        monkeypatch.setenv(key, "inherited")
        if not inherited:
            monkeypatch.delenv(key)
    with monkeypatch.context() as isolated:
        audit[case](isolated, tmp_path)
    assert [os.environ.get(key) for key in keys] == ["inherited" if inherited else None] * len(keys)


@pytest.fixture(scope="module")
def actions_during_poll() -> str:
    # Replay the actual handlers in Node without a browser or a running server.
    script = r"""
    import {readFileSync} from "node:fs";
    import {runInNewContext} from "node:vm";
    const app = readFileSync("nodehq/static/app.js", "utf8");
    const handlers = app.slice(app.indexOf("async function fetchLocalAI("),
                               app.indexOf("\n}", app.indexOf("async function runSpeedTest(")) + 2);
    for (const action of ["handleModelSwitch", "runSpeedTest"]) for (const oldFirst of [true, false]) {
      const requests = [], rendered = [], feedback = [];
      const context = {
        localHardware: () => true, startStatsRequest: () => ({}),
        requestHardware: async load => (await load()).json(),
        state: {demo: true}, apiUrl: p => p, qs: (() => { const button = {disabled: false, dataset: {}}; return id => id === "run-speedtest-btn" ? button : null; })(), formatMetric: String,
        renderLocalAI: data => rendered.push(data.models.active_model_id),
        beginFeedback: () => ({current: () => true, show: message => feedback.push(message)}),
        apiFetch: async path => {
          if (path.endsWith("/switch")) return {ok: true, json: async () => null};
          if (path.endsWith("/speedtest")) return {ok: true, json: async () => ({ok: true})};
          return {ok: true, json: () => new Promise(resolve => requests.push(resolve))};
        },
      };
      runInNewContext(handlers, context);
      const old = context.fetchLocalAI();
      await context[action]("new");
      // A periodic tick must still share the action's pending request.
      await context.fetchLocalAI();
      const finish = async (index, id) => {
        requests[index]?.({models: {active_model_id: id}});
        await new Promise(resolve => setImmediate(resolve));
      };
      if (oldFirst) await finish(0, "old");
      await finish(1, "new");
      if (!oldFirst) await finish(0, "old");
      await old;
      console.log(action, requests.length, rendered.join(","), feedback.join(","));
    }
    """
    return subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=ROOT, text=True, timeout=10)


def test_switch_refresh_supersedes_pending_poll(actions_during_poll: str) -> None:
    lines = [line.split(" ", 3) for line in actions_during_poll.splitlines()]
    assert [" ".join(line[:3]) for line in lines] == ["handleModelSwitch 2 new"] * 2 + ["runSpeedTest 2 new"] * 2
    assert [line[3] for line in lines[:2]] == ["Model switched"] * 2
    assert all(line[3].startswith("Avg ") for line in lines[2:])


def test_rejects_repeated_reference_in_row(example_ledger_root: Path) -> None:
    ref = "`tests/test_example.py::test_save`"
    with pytest.raises(AssertionError, match="duplicate test"):
        check_ledger(sample(f"{ref}, {ref}"), example_ledger_root)
