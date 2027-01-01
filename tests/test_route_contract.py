"""Every write must have an explicit request and an isolation contract."""

from dataclasses import replace
import hashlib

from fastapi.testclient import TestClient
import pytest
from starlette.routing import Mount, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from nodehq.main import create_app


UPLOAD = "/api/files/upload/"
CONTENT = b"contract"
# Request arguments for each method and route template. Uploads run in order to
# exercise the actual ID issued by init, including checksum and publication.
MUTATING_ROUTES = {
    ("POST", "/api/alerts/test"): {},
    ("POST", "/api/alerts/{id}/ack"): {},
    ("POST", "/api/fleet/wol"): {"json": {"device_id": "windows-pc"}},
    ("PUT", "/api/settings/devices"): {"json": {"aliases": {"mini-pc": "Contract Box"}, "icons": {}, "primary": [], "groups": {}}},
    ("POST", "/api/local-ai/switch"): {"json": {"model_id": "demo-model-b"}},
    ("POST", "/api/local-ai/speedtest"): {},
    ("POST", "/api/services/{service_id}/action"): {"json": {"action": "restart"}},
    ("POST", UPLOAD + "init"): {"json": {"filename": "contract.txt", "total_size": len(CONTENT)}},
    ("POST", UPLOAD + "chunk"): {"content": CONTENT},
    ("POST", UPLOAD + "complete"): {},
    ("POST", "/api/clipboard"): {"json": {"text": "demo note"}},
    ("POST", "/api/transfers"): {"json": {"name": "contract.txt", "size": len(CONTENT)}},
    ("PUT", "/api/transfers/{transfer_id}/chunks/{index}"): {"content": CONTENT},
    ("POST", "/api/transfers/{transfer_id}/complete"): {"json": {"sha256": hashlib.sha256(CONTENT).hexdigest()}},
    ("DELETE", "/api/transfers/{transfer_id}"): {},
    ("DELETE", "/api/clipboard/{clip_id}"): {},
    ("POST", "/api/clipboard/{clip_id}/pin"): {},
    ("POST", "/api/clipboard/{clip_id}/unpin"): {},
    ("PUT", "/api/clipboard/{clip_id}"): {"json": {"body": "edited note"}},
    ("POST", "/api/terminal/sessions"): {"json": {"name": "contract"}},
    ("POST", "/api/terminal/sessions/{session_name:nodehq_session}/stop"): {},
    ("POST", "/api/terminal/key"): {"json": {"session": "local-ai", "key": "Up"}},
    ("POST", "/api/screen/input"): {"json": {"type": "click"}},
    ("WS", "/ws/terminal"): {"type": "input", "data": "tmux ls"},
}


def mutations(routes, prefix=""):
    for route in routes:
        path = prefix + route.path
        if isinstance(route, Mount):
            yield from mutations(route.routes, path)
        elif isinstance(route, WebSocketRoute):
            yield "WS", path
        else:
            for method in route.methods - {"GET", "HEAD", "OPTIONS"}:
                yield method, path


def test_all_mutations_registered(settings):
    assert set(mutations(create_app(settings).routes)) == set(MUTATING_ROUTES)


def check_socket(client, mode, path, message):
    path = "ws://localhost" + path
    if mode == "live":
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect(path):
                pytest.fail("Unauthenticated WebSocket accepted")
        assert rejected.value.code in {4401, 4403}
        return
    with client.websocket_connect(path) as ws:
        assert ws.receive_json()["mode"] == "demo"
        ws.send_json(message)
        reply = ws.receive_json()
        if mode == "hosted":
            assert reply == {"type": "error", "detail": "Read-only demo"}
        else:
            assert reply["type"] == "output"
            assert any("contract" in line for line in reply["lines"])


def live_files(root):
    return {p.relative_to(root): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.mark.parametrize("mode", ["hosted", "live", "demo"])
def test_mutation_boundaries(settings, mode, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A protected request reached a live adapter")

    for target in (
        "subprocess.run", "nodehq.services.fleet._local_config", "nodehq.main.capture_live_screen",
        "nodehq.services.v2_hub.apply_macos_pointer_event", "nodehq.services.v2_services._default_udp_sender",
        "nodehq.services.v2_hub.NodeHQV2Manager._live_speedtest", "httpx.AsyncClient.get",
        "nodehq.services.v2_hub.NodeHQV2Manager._probe_http_ok", "nodehq.services.terminal.TerminalManager.send_key",
        "nodehq.services.local_ai.LocalAITelemetryService.record_speedtest",
    ):
        monkeypatch.setattr(target, forbidden)

    cfg = replace(settings, demo_mode=mode != "live", hosted_demo=mode == "hosted",
                  screen_control_enabled=True, terminal_mode="tmux", tailscale_allowed_users=("tester",))
    headers = {"Origin": "http://localhost"}
    if mode == "demo":
        headers["Tailscale-User-Login"] = "tester"
    app = create_app(cfg)
    share = live_files(cfg.file_browser_root)
    # A well-formed unknown upload id for requests denied before any upload can exist.
    uid = "a" * 32
    with TestClient(app, base_url="http://localhost", headers=headers, client=("127.0.0.1", 1234)) as client:
        for (method, template), request in MUTATING_ROUTES.items():
            path = template.replace("{session_name:nodehq_session}", "contract").format(
                service_id="local-ai", clip_id="missing-clip", transfer_id="a" * 32, index=0, id="missing-alert", device_id="contract")
            if method == "WS":
                check_socket(client, mode, path, request)
                continue
            if path == UPLOAD + "chunk":
                request = dict(request, params={"upload_id": uid, "index": 0})
            elif path == UPLOAD + "complete":
                request = {"json": {"upload_id": uid, "sha256": hashlib.sha256(CONTENT).hexdigest()}}
            response = client.request(method, path, **request)
            body = response.json()
            if mode == "hosted":
                assert response.status_code == 403 and body["detail"] == "Read-only demo", path
            elif mode == "live":
                assert response.status_code in (401, 403), path
                assert "identity" in body["detail"], path
            elif path == "/api/terminal/key":
                assert response.status_code == 403 and body["detail"] == "Terminal keys require live tmux"
            elif template in {
                "/api/terminal/sessions/{session_name:nodehq_session}/stop",
                "/api/alerts/test",
                "/api/alerts/{id}/ack",
                "/api/settings/devices",
                "/api/clipboard/{clip_id}",
                "/api/clipboard/{clip_id}/pin",
                "/api/clipboard/{clip_id}/unpin",
                "/api/transfers",
                "/api/transfers/{transfer_id}/chunks/{index}",
                "/api/transfers/{transfer_id}/complete",
                "/api/transfers/{transfer_id}",
            }:
                assert response.status_code == 403 and body["detail"] == "Read-only demo", path
            else:
                assert response.status_code == 200, (path, body)
                if path == UPLOAD + "init":
                    uid = body["upload_id"]
                elif path == UPLOAD + "chunk":
                    assert body == {"upload_id": uid, "index": 0, "bytes": len(CONTENT)}
                elif path == UPLOAD + "complete":
                    assert client.get("/api/files/download", params={"path": body["filename"]}).content == CONTENT
                elif path == "/api/clipboard":
                    assert app.state.v2.get_clipboard(True)["latest"]["text"] == "demo note"
                elif path == "/api/terminal/sessions":
                    assert body["session"]["mode"] == "demo"
                elif path == "/api/screen/input":
                    assert body["applied"] is False and body["message"] == "Simulated click"
                else:
                    assert body["mode"] == "demo", path
        assert live_files(cfg.file_browser_root) == share
        assert app.state.v2.get_clipboard(False)["latest"] is None
        if mode != "live":
            assert not cfg.fleet_db_path.exists()
            assert [s["name"] for s in app.state.terminal.list_sessions(False)] == ["host"]
