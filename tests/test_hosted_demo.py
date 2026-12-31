from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nodehq import __version__
from nodehq.config import load_settings
from nodehq.main import create_app


def test_hosted_demo_bind_uses_port_and_all_interfaces(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NODEHQ_DEMO", "1")
    monkeypatch.setenv("PORT", "43123")
    monkeypatch.delenv("NODEHQ_HOST", raising=False)
    monkeypatch.delenv("NODEHQ_HOSTED_DEMO", raising=False)
    cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
    assert cfg.hosted_demo is True
    assert cfg.demo_mode is True
    assert cfg.host == "0.0.0.0"
    assert cfg.port == 43123
    assert cfg.allow_no_auth is False
    assert cfg.screen_control_enabled is False


def test_demo_off_ignores_paas_port_and_keeps_loopback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NODEHQ_DEMO", raising=False)
    monkeypatch.delenv("DEMO", raising=False)
    monkeypatch.setenv("PORT", "43123")
    monkeypatch.delenv("NODEHQ_HOST", raising=False)
    cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
    assert cfg.hosted_demo is False
    assert cfg.host == "127.0.0.1"
    monkeypatch.setenv("NODEHQ_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="non-loopback"):
        load_settings(dotenv_path=tmp_path / ".env.missing")


def test_local_demo_preview_stays_loopback_without_hosted_flags(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NODEHQ_DEMO", "1")
    monkeypatch.setenv("NODEHQ_ALLOW_NO_AUTH", "1")
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("NODEHQ_HOSTED_DEMO", raising=False)
    monkeypatch.delenv("NODEHQ_HOST", raising=False)
    cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
    assert cfg.hosted_demo is False
    assert cfg.host == "127.0.0.1"
    monkeypatch.setenv("NODEHQ_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="non-loopback"):
        load_settings(dotenv_path=tmp_path / ".env.missing")


def _hosted_client(settings) -> TestClient:
    cfg = replace(
        settings,
        demo_mode=True,
        hosted_demo=True,
        allow_no_auth=False,
        api_token="",
        host="0.0.0.0",
        tailscale_allowed_users=(),
        screen_control_enabled=False,
        terminal_mode="sandbox",
    )
    return TestClient(create_app(cfg), base_url="https://nodehq.example", client=("203.0.113.10", 443))


def test_hosted_demo_is_public_read_only_and_sanitized(settings) -> None:
    client = _hosted_client(settings)
    headers = {
        "Host": "nodehq.example",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-For": "203.0.113.10",
        "Origin": "https://nodehq.example",
    }
    home = client.get("/", headers=headers)
    assert home.status_code == 200
    assert "theme-glacier" in home.text
    meta = client.get("/api/meta", headers=headers).json()
    assert meta["demo_mode"] is True
    assert meta["read_only"] is True
    fleet = client.get("/api/fleet", headers=headers).json()
    names = [d["name"] for d in fleet["devices"]]
    assert set(names) >= {
        "Mac Studio", "Workstation PC", "iPhone 17 Pro", "Alienware PC"
    }
    blob = str(fleet)
    assert "100.64.x." in blob
    assert "100.64.0." not in blob
    assert "AAA" not in blob
    files = client.get("/api/files/list", headers=headers).json()
    assert {e["name"] for e in files["entries"]} == {"Welcome.txt", "Fleet-notes.txt"}
    notes = client.get("/api/files/download", params={"path": "Fleet-notes.txt"}, headers=headers)
    assert "Alienware PC" in notes.text
    preview = client.get("/api/files/preview", params={"path": "Welcome.txt"}, headers=headers).json()
    assert "in memory only" in preview["content"]
    notes = client.get("/api/files/preview", params={"path": "Fleet-notes.txt"}, headers=headers).json()
    assert "Alienware PC" in notes["content"]
    for method, path in (
        ("post", "/api/clipboard"),
        ("post", "/api/files/upload/init"),
        ("post", "/api/fleet/wol"),
        ("post", "/api/local-ai/switch"),
        ("post", "/api/terminal/sessions"),
        ("post", "/api/screen/input"),
    ):
        response = getattr(client, method)(path, headers=headers, json={"text": "nope", "device_id": "windows-pc", "model_id": "demo-model-a", "name": "x", "type": "click", "filename": "x.txt", "total_size": 1})
        assert response.status_code == 403
        assert response.json()["detail"] == "Read-only demo"


def test_hosted_demo_imports_on_read_only_filesystem(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NODEHQ_DEMO", "1")
    monkeypatch.setenv("NODEHQ_HOSTED_DEMO", "1")
    monkeypatch.setenv("NODEHQ_DB_PATH", ":memory:")
    monkeypatch.delenv("NODEHQ_AUDIT_LOG", raising=False)
    tmp_path.chmod(0o555)
    try:
        cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
        client = TestClient(create_app(cfg), base_url="https://nodehq.example")
        response = client.get("/", headers={"Host": "nodehq.example"})
        assert response.status_code == 200
        assert "NodeHQ" in response.text
        assert client.get("/api/meta", headers={"Host": "nodehq.example"}).json()["read_only"] is True
    finally:
        tmp_path.chmod(0o755)


def test_hosted_demo_websocket_rejects_commands(settings) -> None:
    client = _hosted_client(settings)
    headers = {"Host": "nodehq.example", "Origin": "https://public-nodehq.example", "X-Forwarded-Proto": "https"}
    with client.websocket_connect("ws://nodehq.example/ws/terminal", headers=headers) as ws:
        attached = ws.receive_json()
        assert attached["mode"] == "demo"
        assert attached["host"] == "mac-studio.tailnet.ts.net"
        ws.send_json({"type": "input", "data": "whoami"})
        err = ws.receive_json()
        assert err["type"] == "error"
        assert "Read-only" in err["detail"]


def test_hosted_demo_attach_does_not_create_shared_sessions(settings) -> None:
    client = _hosted_client(settings)
    headers = {"Host": "nodehq.example", "Origin": "https://public-nodehq.example", "X-Forwarded-Proto": "https"}
    before = client.get("/api/terminal/sessions", headers=headers).json()["sessions"]
    names_before = sorted(item["name"] for item in before)
    with client.websocket_connect("ws://nodehq.example/ws/terminal?session=visitor-made-this", headers=headers) as ws:
        attached = ws.receive_json()
        assert attached["session"] != "visitor-made-this"
    after = client.get("/api/terminal/sessions", headers=headers).json()["sessions"]
    assert sorted(item["name"] for item in after) == names_before


def test_hosted_demo_uses_consistent_public_gaming_pc_name(settings) -> None:
    client = _hosted_client(settings)
    headers = {"Host": "nodehq.example"}
    fleet = client.get("/api/fleet", headers=headers).json()
    gaming = [d for d in fleet["devices"] if d["id"] == "gaming-pc"]
    assert [d["name"] for d in gaming] == ["Alienware PC"]
    topology = client.get("/api/fleet/topology", headers=headers).json()
    nodes = [n for n in topology["nodes"] if n["id"] == "gaming-pc"]
    assert [n["label"] for n in nodes] == ["Alienware PC"]


def test_release_version_is_consistent(settings) -> None:
    root = Path(__file__).resolve().parents[1]
    project = (root / "pyproject.toml").read_text()
    compose = (root / "docker-compose.yml").read_text()
    assert re.search(r'^version = "([^"]+)"$', project, re.M).group(1) == __version__
    assert re.search(r"^\s+image: nodehq:(\S+)$", compose, re.M).group(1) == __version__
    assert tuple(map(int, __version__.split("."))) >= (1, 2, 0)
    client = _hosted_client(settings)
    assert client.get("/api/meta", headers={"Host": "nodehq.example"}).json()["version"] == __version__
@pytest.mark.parametrize("mode", ["hosted", "server", "query"])
def test_demo_windows_telemetry_never_exposes_configured_hostname(settings, mode: str) -> None:
    secret_host = "Private-Family-Desktop"
    cfg = replace(
        settings,
        demo_mode=mode != "query",
        hosted_demo=mode == "hosted",
        allow_no_auth=False,
        api_token="" if mode == "hosted" else settings.api_token,
        host="0.0.0.0" if mode == "hosted" else settings.host,
        tailscale_allowed_users=(),
        screen_control_enabled=False,
        terminal_mode="sandbox",
        windows_agent_hostname=secret_host,
    )
    base_url = "https://nodehq.example" if mode == "hosted" else "http://localhost"
    headers = (
        {"Host": "nodehq.example", "X-Forwarded-Proto": "https", "Origin": "https://nodehq.example"}
        if mode == "hosted"
        else {"X-API-Token": cfg.api_token}
    )
    params = {"demo": 1} if mode == "query" else {}
    with TestClient(create_app(cfg), base_url=base_url, headers=headers) as client:
        win = client.get("/api/telemetry/windows", params=params)
        assert win.status_code == 200
        data = win.json()
        assert data["mode"] == "demo"
        assert data["hostname"] == "Windows-PC"
        assert data["source_host"] == "Windows-PC"
        assert secret_host not in win.text
        fleet = client.get("/api/fleet", params=params)
        assert fleet.status_code == 200
        assert secret_host not in fleet.text
