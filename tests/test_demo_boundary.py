from dataclasses import replace
import hashlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from nodehq.config import load_settings
from nodehq.main import create_app
from nodehq.services.terminal import TerminalManager


@pytest.mark.parametrize("forced", [True, False], ids=["server-demo", "request-demo"])
def test_every_demo_route_is_isolated(settings, monkeypatch, forced):
    def forbidden(*args, **kwargs):
        pytest.fail("Demo called a live adapter")

    for target in ("subprocess.run", "nodehq.services.fleet._local_config", "nodehq.main.capture_live_screen",
                   "nodehq.services.v2_hub.apply_macos_pointer_event", "nodehq.services.v2_services._default_udp_sender",
                   "nodehq.services.v2_hub.NodeHQV2Manager._live_speedtest", "httpx.AsyncClient.get",
                   "nodehq.services.v2_hub.NodeHQV2Manager._probe_http_ok"):
        monkeypatch.setattr(target, forbidden)

    cfg = replace(settings, demo_mode=forced, screen_control_enabled=True, terminal_mode="tmux",
                  tailscale_allowed_users=("tester",), screen_vnc_url="https://private.example")
    client = TestClient(create_app(cfg), base_url="http://localhost",
                        headers={"Tailscale-User-Login": "tester", "Origin": "http://localhost"})
    params = {"demo": int(not forced)}
    assert client.get("/api/meta").json()["demo_mode"] is forced
    for path in ("fleet", "fleet/topology", "local-ai", "services", "screen/info", "terminal/sessions",
                 "local-ai/tokens-24h", "telemetry/windows"):
        assert client.get("/api/" + path, params=params).json()["mode"] == "demo"
    assert client.get("/api/screen/info", params=params).json()["vnc_url"] is None
    assert client.get("/api/screen/snapshot", params=params).content.startswith(b"\x89PNG")
    assert client.post("/api/screen/input", params=params, json={"type": "click", "demo": False}).json()["applied"] is False
    assert client.post("/api/fleet/wol", params=params, json={"device_id": "windows-pc"}).json()["mode"] == "demo"
    assert client.post("/api/local-ai/speedtest", params=params).json()["mode"] == "demo"
    assert client.post("/api/terminal/sessions", params=params, json={"name": "scratch"}).json()["session"]["mode"] == "demo"
    with client.websocket_connect("ws://localhost/ws/terminal?session=scratch&demo=" + str(params["demo"]),
                                  headers={"Origin": "http://localhost"}) as ws:
        assert ws.receive_json()["mode"] == "demo"
        ws.send_json({"type": "create", "name": "another"})
        assert ws.receive_json()["mode"] == "demo"
        ws.send_json({"type": "input", "data": "tmux ls"})
        assert any("another" in line for line in ws.receive_json()["lines"])

    client.app.state.v2.push_clipboard("live fixture", demo=False)
    assert client.get("/api/clipboard", params=params).json()["latest"] is None
    assert client.post("/api/clipboard", params=params, json={"text": "demo fixture"}).status_code == 200
    assert client.app.state.v2.get_clipboard(False)["latest"]["text"] == "live fixture"

    names = [e["name"] for e in client.get("/api/files/list", params=params).json()["entries"]]
    assert "Welcome.txt" in names and "notes.txt" not in names
    for endpoint in ("preview", "download"):
        assert client.get("/api/files/" + endpoint, params={**params, "path": "notes.txt"}).status_code == 404
    upload = client.post("/api/files/upload/init", params=params, json={"filename": "demo.txt", "total_size": 3}).json()
    uid = upload["upload_id"]
    assert client.post("/api/files/upload/chunk", params={**params, "upload_id": uid, "index": 0}, content=b"abc").is_success
    assert client.post("/api/files/upload/complete", params=params,
                       json={"upload_id": uid, "sha256": hashlib.sha256(b"abc").hexdigest()}).is_success
    assert client.get("/api/files/download", params={**params, "path": "demo.txt"}).content == b"abc"
    assert not (settings.file_browser_root / "demo.txt").exists()
    assert not (settings.file_browser_root / ".nodehq_staging").exists()


def test_demo_alias(monkeypatch, tmp_path):
    import os

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    (tmp_path / ".env").write_text("NODEHQ_DEMO=0\n")
    monkeypatch.setenv("DEMO", "1")
    monkeypatch.setenv("NODEHQ_DEMO", "0")
    assert load_settings().demo_mode is False
    monkeypatch.delenv("NODEHQ_DEMO")
    assert load_settings().demo_mode is True


def test_tmux_create_failure_and_attach_existing_session(monkeypatch):
    terminal = TerminalManager("tmux", allowlist_configured=True)
    def fake_run(argv, **kwargs):
        if argv[1] == "list-sessions":
            return subprocess.CompletedProcess(argv, 0, stdout="build|2|0|$1|42-90-100|%3|100\n")
        if argv[1] == "if-shell" and "capture-pane" in argv[-1]:
            return subprocess.CompletedProcess(argv, 0, stdout="nodehq-ok\nexisting output\n  \n\n")
        assert argv[1] == "new-session"
        return subprocess.CompletedProcess(argv, 1)
    monkeypatch.setattr(subprocess, "run", fake_run)
    attached = terminal.attach("build", demo=False)
    assert attached["session"] == "build"
    assert attached["banner"] == ["existing output"]
    with pytest.raises(ValueError, match="could not create"):
        terminal.create_session("duplicate")
