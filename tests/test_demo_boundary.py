from dataclasses import replace
from decimal import Decimal
import hashlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from nodehq.config import load_settings
from nodehq.main import create_app
from nodehq.services.local_ai import LocalAITelemetryService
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


@pytest.mark.parametrize("mode", ["local", "hosted", "authenticated", "request"])
def test_demo_roles_only_receive_synthetic_labels(settings, mode):
    cfg = replace(settings, demo_mode=mode != "request", hosted_demo=mode == "hosted",
                  allow_no_auth=mode == "local", api_token="" if mode == "local" else settings.api_token,
                  local_llm_label="private-model", windows_agent_hostname="private-machine",
                  screen_vnc_label="private-display")
    headers = {} if mode in {"local", "hosted"} else {"X-API-Token": cfg.api_token}
    with TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client:
        for path in ("meta", "local-ai", "fleet", "services", "telemetry/windows", "screen/info"):
            response = client.get("/api/" + path, params={"demo": int(mode == "request")})
            assert response.status_code == 200
            assert "private-" not in response.text
        if mode == "request":
            assert client.get("/api/meta").json()["local_llm_label"] == cfg.local_llm_label
            assert client.get("/api/screen/info").json()["vnc_label"] == cfg.screen_vnc_label


@pytest.mark.parametrize("mode", ["local", "hosted", "authenticated", "request"])
@pytest.mark.parametrize("configured", [False, True])
def test_demo_capabilities_and_prices_are_synthetic(settings, mode, configured):
    cfg = replace(
        settings, demo_mode=mode != "request", hosted_demo=mode == "hosted",
        allow_no_auth=mode == "local", api_token="" if mode == "local" else settings.api_token,
        blender_render_dir=settings.file_browser_root if configured else None,
        local_llm_configured=configured, llama_server_url=settings.llama_server_url if configured else "",
        screen_control_enabled=configured, cloud_input_usd_per_1m=71.25, cloud_output_usd_per_1m=98.75,
    )
    headers = {} if mode in {"local", "hosted"} else {"X-API-Token": cfg.api_token}
    params = {"demo": int(mode == "request")}
    with TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client:
        meta = client.get("/api/meta", params=params).json()
        assert meta["demo_mode"] is cfg.demo_mode  # A request preview can still switch back to live.
        assert meta["blender_configured"] is True
        assert meta["local_ai_configured"] is True
        assert meta["screen_control_enabled"] is False
        assert meta["read_only"] is cfg.hosted_demo
        snapshot = client.get("/api/local-ai", params=params).json()
        assert snapshot["configured"] is True
        usage = client.get("/api/local-ai/tokens-24h", params=params).json()
        assert usage == snapshot["token_usage_24h"]
        assert (usage["input_usd_per_1m"], usage["output_usd_per_1m"]) == (3.0, 15.0)
        saved = usage["prompt_tokens_24h"] * 3 + usage["gen_tokens_24h"] * 15
        assert usage["cloud_saved_usd_24h"] == float(round(Decimal(saved) / 1_000_000, 2))

        if mode == "request":
            live = client.get("/api/meta").json()
            for flag in ("blender_configured", "local_ai_configured", "screen_control_enabled"):
                assert live[flag] is configured
            rates = client.get("/api/local-ai/tokens-24h").json()
            assert (rates["input_usd_per_1m"], rates["output_usd_per_1m"]) == (71.25, 98.75)


def test_demo_snapshot_without_store_ignores_custom_rates():
    service = LocalAITelemetryService("", cloud_input_usd_per_1m=71.25, cloud_output_usd_per_1m=98.75)
    summary = service.get_demo_snapshot()["token_usage_24h"]
    assert (summary["input_usd_per_1m"], summary["output_usd_per_1m"]) == (3.0, 15.0)


def test_simulated_input_never_reaches_live_audit(settings, tmp_path, capsys):
    log = tmp_path / "live.jsonl"
    cfg = replace(settings, audit_log=log, screen_control_enabled=False)
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        assert client.post("/api/screen/input?demo=1", json={"type": "click"}).is_success
        assert client.post("/api/screen/input?demo=1", json={"type": "invalid"}).status_code == 400
        assert log.read_bytes() == b""
        assert not client.get("/api/timeline").json()["events"]
        stderr = capsys.readouterr().err
        assert '"result":"simulated"' in stderr and '"result":"rejected"' in stderr
        assert client.post("/api/screen/input", json={"type": "click"}).status_code == 403
        assert '"result":"disabled"' in log.read_text()


@pytest.mark.parametrize("server_demo", [True, False])
def test_in_memory_demo_share_round_trip_without_host_storage(settings, monkeypatch, server_demo):
    cfg = replace(settings, demo_mode=server_demo)
    headers = {"X-API-Token": cfg.api_token}
    params = {"demo": int(not server_demo)}
    with TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client:
        def forbidden(*args, **kwargs):
            pytest.fail("Demo share attempted to create host storage")

        monkeypatch.setattr("tempfile.TemporaryDirectory", forbidden)
        monkeypatch.setattr("nodehq.services.v2_hub.ChunkedUploadManager", forbidden)
        before = {p: p.read_bytes() for p in cfg.file_browser_root.rglob("*") if p.is_file()}
        init = client.post("/api/files/upload/init", params=params, json={
            "filename": "Welcome.txt", "chunk_size": 2, "total_size": 3,
        })
        uid = init.json()["upload_id"]
        chunk = "/api/files/upload/chunk"
        args = {**params, "upload_id": uid, "index": 0}
        assert client.post(chunk, params={**args, "sha256": "0" * 64}, content=b"ab").status_code == 400
        assert client.post(chunk, params={**args, "index": 1}, content=b"c").is_success
        complete = "/api/files/upload/complete"
        body = {"upload_id": uid, "sha256": hashlib.sha256(b"abc").hexdigest()}
        assert client.post(complete, params=params, json=body).status_code == 400
        assert client.post(chunk, params=args, content=b"ab").is_success
        assert client.post(complete, params=params, json={**body, "sha256": "0" * 64}).status_code == 400
        published = client.post(complete, params=params, json=body).json()
        assert published["filename"] == "Welcome (2).txt"
        query = {**params, "path": published["filename"]}
        assert client.get("/api/files/preview", params=query).json()["content"] == "abc"
        partial = client.get("/api/files/download", params=query, headers={"Range": "bytes=1-2"})
        assert partial.status_code == 206 and partial.content == b"bc"
        names = {entry["name"] for entry in client.get("/api/files/list", params=params).json()["entries"]}
        assert names == {"Welcome.txt", "Welcome (2).txt"}
        assert client.get("/api/files/download", params={**params, "path": "../Welcome.txt"}).status_code == 403
        assert before == {p: p.read_bytes() for p in cfg.file_browser_root.rglob("*") if p.is_file()}
        if not server_demo:
            assert client.get("/api/files/download", params={"path": published["filename"]}).status_code == 404


def test_demo_share_reserves_bytes_and_limits_pending_and_completed_files(monkeypatch):
    from nodehq.services import demo_share

    monkeypatch.setattr(demo_share, "MAX_DEMO_BYTES", 4)
    monkeypatch.setattr(demo_share, "MAX_DEMO_FILES", 2)
    share = demo_share.DemoShare({})
    uid = share.init_upload("first.bin", 4, chunk_size=4)
    with pytest.raises(ValueError, match="quota"):
        share.init_upload("second.bin", 1, chunk_size=1)
    share.put_chunk(uid, 0, b"abcd", None)
    share.complete(uid, hashlib.sha256(b"abcd").hexdigest())
    with pytest.raises(ValueError, match="quota"):
        share.init_upload("second.bin", 1, chunk_size=1)
    share.init_upload("empty.txt", 0, chunk_size=1)
    with pytest.raises(ValueError, match="quota"):
        share.init_upload("extra.txt", 0, chunk_size=1)
    monkeypatch.setattr(demo_share, "UPLOAD_IDLE_SECONDS", -1)
    share.init_upload("reclaimed.txt", 0, chunk_size=1)
    assert share.read("first.bin") == b"abcd"
