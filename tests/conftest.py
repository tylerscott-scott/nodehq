from __future__ import annotations

import os
import subprocess
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

os.environ["NODEHQ_TESTING"] = "1"
os.environ["NODEHQ_DB_PATH"] = ":memory:"

from nodehq.config import Settings
from nodehq.devices import _read_devices
from nodehq.main import create_app
from nodehq.services.map_overlays import reset_local_network_cache


@pytest.fixture(autouse=True)
def isolate_host_adapters(monkeypatch, tmp_path):
    _read_devices.cache_clear()
    reset_local_network_cache()
    monkeypatch.setenv("FILE_BROWSER_ROOT", str(tmp_path / "shared"))
    monkeypatch.setenv("NODEHQ_AUDIT_LOG", str(tmp_path / "audit.jsonl"))

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("Host processes are disabled in pytest")

    def unexpected(*args, **kwargs):
        pytest.fail("A real desktop adapter was requested")

    monkeypatch.setattr(subprocess, "Popen", unavailable)
    monkeypatch.setattr("nodehq.services.v2_hub._load_coregraphics", unexpected)
    monkeypatch.setattr("nodehq.main.capture_live_screen", unexpected)
    monkeypatch.setattr("nodehq.services.v2_services._default_udp_sender", unexpected)
    yield
    _read_devices.cache_clear()
    reset_local_network_cache()


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture()
def tmp_root(tmp_path: Path) -> Path:
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "notes.txt").write_text("hello nodehq\nline 2\n", encoding="utf-8")
    (shared / "sub").mkdir()
    (shared / "sub" / "config.json").write_text('{"ok": true}\n', encoding="utf-8")
    (shared / "bin.dat").write_bytes(b"\x89PNG\x00\x01\x02")
    (shared / ".env").write_text("DUMMY_TEST_TOKEN=fixture\n", encoding="utf-8")
    (shared / "private.pem").write_text("PRIVATE KEY\n", encoding="utf-8")
    (shared / "fleet.db").write_bytes(b"SQLite format 3\x00")
    return shared


@pytest.fixture()
def settings(tmp_root: Path, tmp_path: Path) -> Settings:
    return Settings(
        host="127.0.0.1",
        port=8765,
        tailscale_allowed_users=(),
        api_token="test-automation-token",
        demo_mode=False,
        llama_server_url="http://127.0.0.1:8080",
        file_browser_root=tmp_root,
        terminal_mode="sandbox",
        screen_vnc_url="",
        screen_vnc_label="macOS Screen Sharing",
        allowed_origins=(),
        fleet_db_path=tmp_path / "test_fleet.db",
        cloud_input_usd_per_1m=3.0,
        cloud_output_usd_per_1m=15.0,
        windows_agent_hostname="Windows PC",
    )


@pytest.fixture()
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings), base_url="http://localhost", headers={"X-API-Token": settings.api_token})
