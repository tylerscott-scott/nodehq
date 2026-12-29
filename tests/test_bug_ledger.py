"""Check the public bug ledger without importing or executing the referenced tests."""

import ast
import asyncio
import re
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from nodehq.config import Settings
from nodehq.main import create_app
from nodehq.services.local_ai import LocalAITelemetryService


ROOT = Path(__file__).resolve().parents[1]
HEADER = "| ID | Date | Symptom | Root cause | Fix | Regression test |\n|---|---|---|---|---|---|"


def declared_tests(path: Path) -> set[str]:
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        return {node.name for node in ast.parse(source).body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and (node.name == "main" if path.name == "smoke-wheel.py" else node.name.startswith("test_"))}

    # NodeHQ uses named async Playwright scenarios and Swift Testing methods.
    # Mask quoted route globs before mistaking slash-star for a block comment.
    source = re.sub(
        r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""",
        " ", source, flags=re.S,
    )
    if path.suffix == ".mjs":
        return set(re.findall(r"^(?:export )?async function (verify\w+)\s*\(", source, re.M))
    return set(re.findall(r'^\s*@Test(?:\(.*\))?\s+func (\w+)\s*\(', source, re.M))


def check_ledger(text: str, root: Path) -> None:
    intro, header, table = text.partition(HEADER)
    assert header and table.strip(), "missing header or zero entries"
    assert "|" not in intro, "row outside the ledger"
    ids: set[str] = set()
    files: dict[Path, set[str]] = {}
    for line in table.strip().splitlines():
        cells = [s.strip() for s in line.split("|")]
        assert len(cells) == 8 and not cells[0] and not cells[-1], f"malformed row: {line}"
        assert all(cells[1:-1]), f"missing field: {line}"
        _, bug, day, _, _, fix, ref, _ = cells
        assert re.fullmatch(r"BUG-(?:\d{3}|[1-9]\d{3,})", bug) and bug != "BUG-000", bug
        assert bug not in ids, f"duplicate ID: {bug}"
        ids.add(bug)
        try:
            assert date.fromisoformat(day).isoformat() == day, bug
        except ValueError:
            raise AssertionError(f"{bug}: invalid date {day}") from None
        assert re.fullmatch(r"#[1-9]\d*", fix), f"{bug}: invalid PR"
        match = re.fullmatch(
            r"`(scripts/smoke-wheel\.py|tests/test_\w+\.py|tests/e2e/\w+\.mjs|"
            r"companion/macos-notch/Tests/\w+/\w+\.swift)::(\w+)`", ref,
        )
        assert match, f"{bug}: invalid test reference {ref}"
        file, name = match.groups()
        path = root / file
        assert path.is_file(), f"{bug}: missing file {file}"
        if path not in files:
            files[path] = declared_tests(path)
        assert name in files[path], f"{bug}: missing test {file}::{name}"


def test_bug_ledger() -> None:
    check_ledger((ROOT / "docs/BUG_LEDGER.md").read_text(encoding="utf-8"), ROOT)


def sample(ref: str = "`tests/test_example.py::test_save`") -> str:
    return f"{HEADER}\n| BUG-001 | 2026-12-27 | Save failed. | Wrong path. | #5 | {ref} |"


@pytest.mark.parametrize(("ref", "reason"), [
    ("", "missing field"),
    ("none", "invalid test"),
    ("`tests/test_missing.py::test_save`", "missing file"),
    ("`tests/test_example.py::`", "invalid test"),
    ("`tests/test_example.py::test_sav`", "missing test"),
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


@pytest.mark.parametrize("broken", [
    HEADER, sample() + "\nbroken row", sample().replace("BUG-001", "001"),
    sample().replace("Wrong path.", ""), sample().replace("12-27", "02-30"),
    sample().replace("#5", "TBD"), sample() + "\n" + sample().splitlines()[-1],
])
def test_rejects_bad_ledger(tmp_path: Path, broken: str) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_example.py").write_text("def test_save(): pass")
    check_ledger(sample(), tmp_path)
    with pytest.raises(AssertionError):
        check_ledger(broken, tmp_path)


@pytest.mark.parametrize(("file", "declaration", "name"), [
    ("tests/e2e/example.mjs", "export async function verifySave(page) {}", "verifySave"),
    ("companion/macos-notch/Tests/Example/Save.swift", '@Test("Save")\nfunc save() {}', "save"),
])
def test_exact_scenario_names(tmp_path: Path, file: str, declaration: str, name: str) -> None:
    path = tmp_path / file
    path.parent.mkdir(parents=True)
    ledger = sample(f"`{file}::{name}`")
    path.write_text('const glob = "**/api/*";\n' + declaration + '\n// */' if file.endswith(".mjs") else declaration)
    check_ledger(ledger, tmp_path)
    path.write_text(f"/* {declaration} */\n" + declaration.replace(name, name + "Old"))
    with pytest.raises(AssertionError, match="missing test"):
        check_ledger(ledger, tmp_path)


# Focused guards for historical gaps on main.
STATIC = ROOT / "nodehq/static"
COMPANION = ROOT / "companion/macos-notch/Sources/nodehq-notch"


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


@pytest.mark.anyio
async def test_active_name_requires_current_model(
    measured: LocalAITelemetryService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    measured.build_live_snapshot({}, {"model_path": "one"}, [], "", host_telemetry={})
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json={})))
    assert await measured.active_model_name() is None


def test_placeholder_is_not_a_model(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client.app.state.local_ai, "active_model_name", AsyncMock(return_value="No model loaded"))
    assert client.get("/api/local-ai/models").json()["models"] == []


def test_busy_slot_blocks_fallback(measured: LocalAITelemetryService) -> None:
    slots = [{"is_processing": True}, {}]
    snap = measured.build_live_snapshot({}, {"model_path": "one"}, slots, "", host_telemetry={})
    assert snap["performance"]["gen_tps"] is None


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
        assert re.search(r"--https=(\d+) http://[^ ]+:\1$", command)
