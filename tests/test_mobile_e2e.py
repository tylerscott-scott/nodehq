"""Run the real live routes with disposable storage and no host adapters."""

from dataclasses import replace
import os
from pathlib import Path
import shutil
import socket
from subprocess import Popen
from threading import Thread
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest
import uvicorn

from nodehq.config import Settings
from nodehq.main import create_app
from nodehq.services.screen import render_demo_snapshot_png

ROOT = Path(__file__).resolve().parents[1]


def run_browser(*args: str) -> int:
    # Only the browser runner needs process access. Keep conftest's host
    # process guard in effect for the server, including its worker threads.
    with Popen(["node", *args], cwd=ROOT) as child:
        try:
            return child.wait(timeout=180)
        finally:
            if child.poll() is None:
                child.kill()


@pytest.fixture(scope="module")
def mobile_browser() -> None:
    preflight = run_browser("tests/e2e/mobile.mjs", "--check") if shutil.which("node") else 77
    if preflight == 77 and os.getenv("REQUIRE_E2E") != "1":
        pytest.skip("Optional browser unavailable")
    assert preflight == 0, "Required mobile browser preflight failed"


# Separate servers keep each viewport's rate limits, spool, and clipboard
# independent. Each browser run retains the original process deadline.
@pytest.mark.parametrize("width,height", [(390, 844), (375, 667), (768, 1024), (320, 568)])
def test_mobile_live(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    mobile_browser: None, width: int, height: int,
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
            app, proxy_headers=False, log_level="warning", timeout_graceful_shutdown=8,
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started
            assert run_browser("tests/e2e/mobile.mjs", str(port), str(width), str(height)) == 0
        finally:
            server.should_exit = True
            thread.join(timeout=12)
            if thread.is_alive():
                server.force_exit = True
                thread.join(timeout=3)
                pytest.fail("Mobile fixture failed to shut down gracefully")
        sender.assert_called_once()  # Only the explicit Wake, never Enter on Close.
