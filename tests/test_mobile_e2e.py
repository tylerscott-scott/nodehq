"""Run the real live routes with disposable storage and no host adapters."""

from dataclasses import replace
import os
from pathlib import Path
import shutil
import socket
from subprocess import Popen
from threading import Thread
from time import monotonic, sleep
from unittest.mock import AsyncMock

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


def test_mobile_live(settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    preflight = run_browser("tests/e2e/verify.mjs", "--check") if shutil.which("node") else 77
    if preflight == 77 and os.getenv("REQUIRE_E2E") != "1":
        pytest.skip("Optional browser unavailable")
    assert preflight == 0, "Required mobile browser preflight failed"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "unused"))
    monkeypatch.delenv("NODEHQ_ALIASES", raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: "sample-studio")
    status = {
        "Self": {"ID": "studio", "HostName": "Mac Studio", "OS": "macOS"},
        "Peer": {
            "pc": {"ID": "pc", "HostName": "Alienware PC", "Online": True, "OS": "Windows"},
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
    (shared / "notes.txt").write_text("Sample notes", encoding="utf-8")
    with socket.socket() as listener:
        listener.bind((settings.host, 0))
        port = listener.getsockname()[1]
        cfg = replace(
            settings, port=port, tailscale_allowed_users=("tester",), api_token="",
            local_llm_configured=True, llama_server_url="", screen_control_enabled=True,
            file_browser_root=shared,
        )
        app = create_app(cfg)
        app.state.v2._schedule_pings = lambda targets: None
        app.state.v2._live_speedtest = lambda: dict(app.state.v2._demo_speedtest(), mode="live")
        snapshot = dict(app.state.local_ai.get_demo_snapshot(), mode="live")
        app.state.local_ai.get_snapshot = AsyncMock(return_value=snapshot)
        server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.02)
            assert server.started
            assert run_browser("tests/e2e/mobile.mjs", str(port)) == 0
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()
