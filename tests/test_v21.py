from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

from nodehq.services.fleet import friendly_peer_name, parse_tailscale_status
from nodehq.services.v2_hub import _llama_host_port
from nodehq.services.v2_services import inspect_render_progress


def test_blender_counts_nested_frame_folders(tmp_path: Path) -> None:
    root = tmp_path / "v36_frames"
    for act in ("act1", "act2", "act3"):
        folder = root / act
        folder.mkdir(parents=True)
        (folder / f"{act}.png").write_bytes(b"png")
    hidden = root / ".cache"
    hidden.mkdir()
    (hidden / "skip.png").write_bytes(b"png")
    (root / "top.exr").write_bytes(b"exr")
    prog = inspect_render_progress(str(root), total_frames=900)
    assert prog["frames_done"] == 4


def test_hub_uses_frames_done_key(tmp_path: Path, monkeypatch) -> None:
    from nodehq.config import Settings
    from nodehq.services.v2_hub import NodeHQV2Manager
    frames = tmp_path / "renders"
    nested = frames / "act1"
    nested.mkdir(parents=True)
    (nested / "0001.png").write_bytes(b"png")
    (nested / "0002.png").write_bytes(b"png")
    settings = Settings(
        host="127.0.0.1",
        port=8765,
        tailscale_allowed_users=(),
        api_token="",
        demo_mode=False,
        llama_server_url="http://127.0.0.1:9001",
        file_browser_root=tmp_path,
        terminal_mode="sandbox",
        screen_vnc_url="",
        screen_vnc_label="screen",
        allowed_origins=(),
        blender_render_dir=frames,
        blender_total_frames=900,
    )
    probe = Mock(return_value=True)
    monkeypatch.setattr(NodeHQV2Manager, "_probe_http_ok", probe)
    hub = NodeHQV2Manager(settings)
    status = hub.get_blender_status(demo=False)
    assert status["frames_done"] == 2
    assert status["frames_total"] == 900
    services = hub.get_services(demo=False)
    probe.assert_called_once_with("http://127.0.0.1:9001/health")
    local_ai = next(s for s in services["services"] if s["id"] == "local-ai")
    assert local_ai["metric"] == "127.0.0.1:9001"


def test_llama_host_port() -> None:
    assert _llama_host_port("http://127.0.0.1:9001") == "127.0.0.1:9001"


def test_localhost_ios_becomes_iphone() -> None:
    assert friendly_peer_name("localhost", "iOS") == "iPhone"
    assert friendly_peer_name("localhost", "iPadOS") == "iPad"


def test_peer_alias_env(monkeypatch) -> None:
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", "/nonexistent/devices.local.json")
    monkeypatch.setenv("NODEHQ_ALIASES", '{"localhost": "Studio Phone"}')
    assert friendly_peer_name("localhost", "iOS") == "Studio Phone"


def test_linux_peers_are_other_tier_and_desktops_primary(monkeypatch) -> None:
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", "/nonexistent/devices.local.json")
    sample = {
        "Self": {"ID": "self-1", "HostName": "mac-studio", "TailscaleIPs": ["100.64.0.11"], "OS": "macOS", "Online": True},
        "Peer": {
            "p1": {"ID": "p1", "HostName": "localhost", "DNSName": "localhost.", "TailscaleIPs": ["100.64.0.21"], "OS": "iOS", "Online": True},
            "p2": {"ID": "p2", "HostName": "office-mini", "TailscaleIPs": ["100.64.0.40"], "OS": "linux", "Online": True},
            "p3": {"ID": "p3", "HostName": "build-server-2", "TailscaleIPs": ["100.64.0.41"], "OS": "linux", "Online": True},
            "p4": {"ID": "p4", "HostName": "workshop-desktop", "TailscaleIPs": ["100.64.0.33"], "OS": "windows", "Online": True},
        },
    }
    parsed = parse_tailscale_status(sample)
    iphone = next(d for d in parsed["devices"] if d["name"] == "iPhone")
    assert iphone["tier"] == "primary"
    mini = next(d for d in parsed["devices"] if d["name"] == "office-mini")
    assert mini["tier"] == "other"
    build = next(d for d in parsed["devices"] if d["name"] == "build-server-2")
    assert build["tier"] == "other"
    desktop = next(d for d in parsed["devices"] if d["name"] == "workshop-desktop")
    assert desktop["tier"] == "primary"
    assert desktop["status"] == "online"
