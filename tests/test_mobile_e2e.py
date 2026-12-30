"""Run the real live routes with disposable storage and no host adapters."""

from collections.abc import Callable, Iterator
from dataclasses import replace
import os
from pathlib import Path
import shutil
import socket
from subprocess import PIPE, Popen
from threading import Thread
from time import monotonic, sleep
from unittest.mock import AsyncMock, MagicMock, Mock, call

import pytest
import uvicorn

from nodehq.config import Settings
from nodehq.main import create_app
from nodehq.services.screen import render_demo_snapshot_png

ROOT = Path(__file__).resolve().parents[1]


BrowserRun = Callable[[int, int, int], None]


@pytest.fixture(scope="module")
def mobile_browser() -> Iterator[BrowserRun]:
    # Only the browser runner needs process access. Keep conftest's host
    # process guard in effect for the server, including its worker threads.
    command = ["node", "tests/e2e/mobile.mjs"]
    preflight = 77
    if shutil.which("node"):
        with Popen([*command, "--check"], cwd=ROOT) as probe:
            try:
                preflight = probe.wait(timeout=180)
            finally:
                if probe.poll() is None:
                    probe.kill()
    if preflight == 77 and os.getenv("REQUIRE_E2E") != "1":
        pytest.skip("Optional browser unavailable")
    assert preflight == 0, "Required mobile browser preflight failed"

    # Share the Chrome process, never its page context or a server. The child
    # acknowledges each viewport only after all assertions and context close.
    deadline = monotonic() + 300
    with Popen([*command, "--batch"], cwd=ROOT, stdin=PIPE, stdout=PIPE, text=True) as child:
        assert child.stdin and child.stdout
        commands, replies = child.stdin, child.stdout

        def run(port: int, width: int, height: int) -> None:
            if monotonic() >= deadline:
                pytest.fail("Mobile browser budget exhausted")
            command_line = f"{port} {width} {height}\n"
            commands.write(command_line)
            commands.flush()
            # A pipe read alone could outlive the aggregate budget.
            result: list[str] = []
            reader = Thread(target=lambda: result.append(replies.readline()), daemon=True)
            reader.start()
            reader.join(timeout=max(0, deadline - monotonic()))
            if reader.is_alive():
                child.kill()
                pytest.fail("Mobile browser budget exhausted")
            assert result == [f"passed {command_line}"], f"Browser failed at {width}px"

        try:
            yield run
            commands.close()
            assert child.wait(timeout=max(0, deadline - monotonic())) == 0
        finally:
            if child.poll() is None:
                child.kill()


def stop_server(server: uvicorn.Server, thread: Thread) -> None:
    server.should_exit = True
    thread.join(timeout=5)
    if thread.is_alive():
        try:
            pytest.fail("Mobile fixture failed to shut down gracefully within five seconds")
        finally:
            server.force_exit = True
            thread.join(timeout=3)


# Separate servers keep each viewport's rate limits, spool, and clipboard
# independent. All four widths share one monotonic deadline.
@pytest.mark.parametrize("width,height", [(390, 844), (375, 667), (768, 1024), (320, 568)])
def test_mobile_live(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    mobile_browser: BrowserRun, width: int, height: int,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NODEHQ_TRANSFER_DIR", str(tmp_path / "spool"))
    sender = Mock()
    monkeypatch.setattr("nodehq.services.v2_services._default_udp_sender", sender)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "unused"))
    monkeypatch.delenv("NODEHQ_ALIASES", raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: "sample-studio")
    status = {
        "Self": {"ID": "studio", "HostName": "Mac Studio", "OS": "macOS", "TailscaleIPs": ["studio.invalid"]},
        "Peer": {
            "pc": {"ID": "pc", "HostName": "Alienware PC", "Online": True, "OS": "Windows", "TailscaleIPs": ["pc.invalid"]},
            "tablet": {"ID": "tablet", "HostName": "iPad", "OS": "iPadOS", "Online": True},
            "build": {"ID": "build", "HostName": "Shared build workstation", "OS": "Linux"},
        },
    }
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status)
    monkeypatch.setattr("nodehq.services.v2_hub.read_status", lambda: status)
    monkeypatch.setattr("nodehq.main.capture_live_screen", lambda: (render_demo_snapshot_png(), "image/png"))
    monkeypatch.setattr("nodehq.services.v2_hub.apply_macos_pointer_event", lambda event: True)

    shared = tmp_path / "mobile"
    shared.mkdir()
    renders = tmp_path / "renders"
    renders.mkdir()
    (shared / "notes.txt").write_text("Sample notes", encoding="utf-8")
    with socket.socket() as listener:
        listener.bind((settings.host, 0))
        port = listener.getsockname()[1]
        cfg = replace(
            settings, port=port, tailscale_allowed_users=("tester",), api_token="",
            local_llm_configured=True, llama_server_url="", screen_control_enabled=True,
            file_browser_root=shared, wol_allowlist=(("pc", "02:00:00:00:00:01"),),
            local_llm_label="Studio Inference Server", blender_render_dir=renders,
        )
        app = create_app(cfg)
        assert app.state.transfers.spool == tmp_path / "spool"
        app.state.terminal._sandbox_sessions["host"].cwd = "/example" * 24
        app.state.v2._schedule_pings = lambda targets: None
        app.state.v2._live_speedtest = lambda: dict(app.state.v2._demo_speedtest(), mode="live")
        snapshot = dict(app.state.local_ai.get_demo_snapshot(), mode="live", label=cfg.local_llm_label)
        app.state.local_ai.get_snapshot = AsyncMock(return_value=snapshot)
        server = uvicorn.Server(uvicorn.Config(
            app, proxy_headers=False, log_level="warning", timeout_graceful_shutdown=5,
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started
            mobile_browser(port, width, height)
        finally:
            stop_server(server, thread)
        # The card and the successful Map retry. Failed requests are intercepted.
        assert sender.call_count == 2
        assert sender.call_args_list[0] == sender.call_args_list[1]


def test_viewports_share_remaining_time(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock(return_value=10.0)
    child = MagicMock()
    child.__enter__.return_value = child
    child.wait.return_value = 0
    reader = Mock()
    reader.is_alive.return_value = False

    def start_reader(*, target, daemon):
        reader.start.side_effect = target
        return reader

    monkeypatch.setitem(globals(), "monotonic", clock)
    monkeypatch.setitem(globals(), "Popen", Mock(return_value=child))
    monkeypatch.setitem(globals(), "Thread", start_reader)
    monkeypatch.setattr(shutil, "which", lambda _: "node")
    fixture = mobile_browser.__wrapped__()
    run = next(fixture)
    for now, width in zip((10, 40, 120, 309), (390, 375, 768, 320)):
        clock.return_value = now
        child.stdout.readline.return_value = f"passed 1234 {width} 800\n"
        run(1234, width, 800)
    assert reader.join.call_args_list == [call(timeout=t) for t in (300, 270, 190, 1)]
    clock.return_value = 310
    with pytest.raises(pytest.fail.Exception, match="budget exhausted"):
        run(1234, 320, 800)
    with pytest.raises(StopIteration):
        next(fixture)
    assert child.wait.call_args_list == [call(timeout=180), call(timeout=0)]


def test_slow_shutdown_fails_before_forced_cleanup() -> None:
    server, thread = Mock(force_exit=False), Mock()
    thread.is_alive.return_value = True
    with pytest.raises(pytest.fail.Exception, match="five seconds"):
        stop_server(server, thread)
    assert server.should_exit and server.force_exit
    assert thread.join.call_args_list == [call(timeout=5), call(timeout=3)]
