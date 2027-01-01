"""Device and role checks use synthetic transport peers and isolated storage."""

from __future__ import annotations

from dataclasses import replace
import hmac
import json
from pathlib import Path
import re
import secrets
from unittest.mock import Mock

import httpx
import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from starlette.routing import Mount, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from nodehq.config import Settings, load_settings
from nodehq.main import PUBLIC_READS, create_app
from nodehq.security import VIEWER_READS

IP4 = "100.64.10.10"
IP6 = "fd7a:115c:a1e0::1"
EXPANDED = "FD7A:115C:A1E0:0000:0000:0000:0000:0001"
OTHER = "100.64.10.20"
ADMIN = "operator@example.test"
VIEWER = "observer@example.test"
ORIGIN = "http://localhost"
SERVE = {"Host": "node.example.ts.net", "X-Forwarded-Proto": "https", "Origin": "https://node.example.ts.net"}


@pytest.fixture
def roles(settings: Settings) -> Settings:
    return replace(settings, api_token=secrets.token_urlsafe(), viewer_token=secrets.token_urlsafe(),
                   tailscale_allowed_users=(ADMIN,), tailscale_viewer_users=(VIEWER, ADMIN),
                   llama_server_url="", screen_control_enabled=True)


@pytest.fixture(params=["login", "bearer", "header"])
def viewer(request: pytest.FixtureRequest, roles: Settings) -> dict[str, str]:
    if request.param == "login":
        return {"Tailscale-User-Login": VIEWER.upper()}
    if request.param == "bearer":
        return {"Authorization": "Bearer " + roles.viewer_token}
    return {"X-API-Token": roles.viewer_token}


def make_client(cfg: Settings, peer: str = "127.0.0.1") -> TestClient:
    return TestClient(create_app(cfg), base_url=ORIGIN, client=(peer, 42000))


def denied_socket(client: TestClient, path: str, headers: dict[str, str] | httpx.Headers) -> None:
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("ws://localhost" + path, headers=headers):
            pytest.fail("Socket accepted before authorization")
    assert error.value.code == 4403, path


def test_env_normalizes_devices_and_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    token = secrets.token_urlsafe()
    monkeypatch.setenv("TAILSCALE_ALLOWED_DEVICES", f" {IP4}, {EXPANDED}, {IP6} ")
    monkeypatch.setenv("TAILSCALE_VIEWER_USERS", f" {VIEWER.upper()}, , {ADMIN} ")
    monkeypatch.setenv("NODEHQ_VIEWER_TOKEN", " " + token + " ")
    cfg = load_settings()
    assert cfg.tailscale_allowed_devices == (IP4, IP6)
    assert cfg.tailscale_viewer_users == (VIEWER, ADMIN)
    assert cfg.viewer_token == token
    assert token not in repr(cfg)


@pytest.mark.parametrize("invalid", ["bad-ip", "100.64.10.999", "fd7a:::1", "::1%eth0", "localhost",
                                     IP4 + "/32", IP4 + ":443", IP4 + ",", "," + IP6, IP4 + ", ," + IP6])
def test_invalid_device_fails_startup(monkeypatch: pytest.MonkeyPatch, invalid: str) -> None:
    monkeypatch.setenv("TAILSCALE_ALLOWED_DEVICES", invalid)
    with pytest.raises(ValueError, match="TAILSCALE_ALLOWED_DEVICES entry"):
        load_settings()


@pytest.mark.parametrize("bad", ["x" * 15, " " * 16, "a" * 16 + "é"])
def test_invalid_viewer_token(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("NODEHQ_VIEWER_TOKEN", bad)
    with pytest.raises(ValueError, match="NODEHQ_VIEWER_TOKEN.*16 ASCII"):
        load_settings()


def test_shared_token_is_a_configuration_error(roles: Settings) -> None:
    with pytest.raises(ValueError, match="must differ") as error:
        replace(roles, viewer_token=" " + roles.api_token)
    assert roles.api_token not in str(error.value)


@pytest.mark.parametrize("empty", [None, "", "  "])
def test_optional_device_filter_preserves_access(monkeypatch: pytest.MonkeyPatch, empty: str | None) -> None:
    if empty is None:
        monkeypatch.delenv("TAILSCALE_ALLOWED_DEVICES", raising=False)
    else:
        monkeypatch.setenv("TAILSCALE_ALLOWED_DEVICES", empty)
    monkeypatch.setenv("TAILSCALE_ALLOWED_USERS", ADMIN)
    monkeypatch.setenv("NODEHQ_DEMO", "0")
    cfg = load_settings()
    assert cfg.tailscale_allowed_devices == ()
    with make_client(cfg) as client:
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.get("/api/auth/me").status_code == 401
        headers = {**SERVE, "Tailscale-User-Login": ADMIN}
        assert client.get("/api/auth/me", headers=headers).json() == {"role": "admin", "read_only": False}


@pytest.mark.parametrize("address", [IP4, EXPANDED])
def test_direct_transport_and_serve_accept_both_families(roles: Settings, address: str) -> None:
    cfg = replace(roles, tailscale_allowed_devices=(IP4, IP6))
    token = {"X-API-Token": cfg.api_token}
    with make_client(replace(cfg, host="0.0.0.0", allow_non_loopback=True), address) as direct:
        assert direct.get("/api/meta", headers={**token, "X-Forwarded-For": OTHER}).status_code == 200
        assert direct.get("/api/meta", headers={"Tailscale-User-Login": ADMIN}).status_code == 403
    with make_client(cfg, "::1") as proxy:
        source = {**SERVE, "X-Forwarded-For": address}
        assert proxy.get("/api/auth/me", headers=source).status_code == 401
        for credential in (token, {"Tailscale-User-Login": ADMIN}):
            headers = {**source, **credential}
            assert proxy.get("/api/auth/me", headers=headers).json()["role"] == "admin"
            with proxy.websocket_connect("ws://localhost/ws/terminal?demo=1", headers=headers) as ws:
                assert ws.receive_json()["mode"] == "demo"
        headers = {**source, "Tailscale-User-Login": VIEWER}
        assert proxy.get("/api/auth/me", headers=headers).json()["role"] == "viewer"
        assert proxy.post("/api/fleet/wol", headers=headers).status_code == 403
        denied_socket(proxy, "/ws/terminal", headers)


def test_unlisted_device_denied_and_audited_before_credentials(roles: Settings, tmp_path: Path) -> None:
    log = tmp_path / "access.jsonl"
    cfg = replace(roles, tailscale_allowed_devices=(IP4,), audit_log=log)
    proxy = {**SERVE, "X-Forwarded-For": OTHER}
    with make_client(cfg) as client:
        for credential in ({"Tailscale-User-Login": ADMIN}, {"Authorization": "Bearer " + cfg.api_token},
                           {"X-API-Token": cfg.viewer_token}):
            headers = {**proxy, **credential}
            for path in ("/", "/api/health", "/static/app.js", "/api/auth/me", "/api/fleet?demo=1"):
                result = client.get(path, headers=headers)
                assert result.status_code == 403, path
                assert result.json() == {"detail": "Device not in allowlist"}
            assert client.post("/api/clipboard", headers=headers, json={"text": "sample"}).status_code == 403
            denied_socket(client, "/ws/terminal?demo=1", headers)
    content = log.read_text()
    events = [json.loads(line) for line in content.splitlines()]
    assert len(events) == 21
    assert all(e["peer"] == "127.0.0.1" and e["client_ip"] == OTHER for e in events)
    assert all(e["event"] == "auth.device" and e["result"] == "denied" and e["actor"] is None for e in events)
    assert not any(value in content for value in (ADMIN, cfg.api_token, cfg.viewer_token, IP4, "sample"))


def test_untrusted_forwarding_cannot_grant_access(roles: Settings) -> None:
    cfg = replace(roles, host="0.0.0.0", allow_non_loopback=True, tailscale_allowed_devices=(IP4,))
    headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": IP4, "X-API-Token": cfg.api_token}
    with make_client(cfg, OTHER) as client:
        assert client.get("/api/auth/me", headers=headers).status_code == 403
        denied_socket(client, "/ws/terminal", headers)
    with make_client(cfg) as client:
        for proto in ("", "http"):
            assert client.get("/api/meta", headers={**headers, "X-Forwarded-Proto": proto}).status_code == 403
        for values in ([], [""], ["unknown"], [f"{IP4}, {OTHER}"], [f"{OTHER}, {IP4}"], [IP4, IP4]):
            pairs = [*SERVE.items(), ("X-API-Token", cfg.api_token), *(("X-Forwarded-For", v) for v in values)]
            assert client.get("/api/meta", headers=pairs).status_code == 403
        assert client.get("/api/meta", headers={**headers, "Tailscale-Funnel-Request": "1"}).status_code == 403


def test_viewer_only_deployment_requires_credentials(roles: Settings) -> None:
    cfg = replace(roles, api_token="", tailscale_allowed_users=())
    with make_client(cfg) as client:
        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/auth/me", headers={"X-API-Token": "wrong"}).status_code == 401
        assert client.get("/api/auth/me", headers=[(b"x-api-token", b"\xff")]).status_code == 401
        assert client.get("/api/meta", headers={"Tailscale-User-Login": "unknown@example.test"}).status_code == 403
        assert client.get("/api/meta?token=unused", headers={"X-API-Token": cfg.viewer_token}).status_code == 401
        assert client.get("/api/auth/me", headers={"Tailscale-User-Login": VIEWER}).json()["role"] == "viewer"
    with make_client(replace(cfg, tailscale_viewer_users=())) as client:
        assert client.get("/api/meta").status_code == 401
        assert client.get("/api/auth/me", headers={"X-API-Token": cfg.viewer_token}).json()["role"] == "viewer"


def test_viewer_token_uses_constant_time_comparison(roles: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    compare = Mock(wraps=hmac.compare_digest)
    with make_client(roles) as client:
        monkeypatch.setattr("nodehq.security.hmac.compare_digest", compare)
        for candidate, expected in [(secrets.token_urlsafe(), 401), (roles.viewer_token, 200)]:
            response = client.get("/api/auth/me", headers={"Authorization": "Bearer " + candidate})
            assert response.status_code == expected
            compare.assert_any_call(candidate, roles.viewer_token)


def test_viewer_dashboard_reads(roles: Settings, viewer: dict[str, str]) -> None:
    with make_client(roles) as client:
        status = client.get("/api/auth/me", headers=viewer)
        assert status.json() == {"role": "viewer", "read_only": True}
        assert status.headers["cache-control"] == "no-store"
        meta = client.get("/api/meta", headers=viewer)
        assert meta.json()["role"] == "viewer" and meta.json()["read_only"]
        assert not meta.json()["screen_control_enabled"]
        assert meta.json()["terminal_mode"] == "disabled"
        demo = client.get("/api/meta?demo=1", headers=viewer).json()
        assert demo["read_only"] and demo["role"] == "viewer"
        assert demo["local_ai_configured"] and demo["blender_configured"]
        assert not demo["screen_control_enabled"] and demo["terminal_mode"] == "disabled"
        assert all(v not in meta.text for v in (ADMIN, VIEWER, roles.api_token, roles.viewer_token))
        for path in ("/", "/api/health", "/static/app.js", "/static/viewer.js", "/static/viewer.css",
                     "/static/manifest.webmanifest", "/favicon.ico", "/og.jpg"):
            response = client.get(path, headers=viewer)
            assert response.status_code == 200, path
            if path == "/":
                assert 'id="viewer-pill"' in response.text
        for path in ("fleet", "fleet/helpers", "fleet/topology", "telemetry/windows", "services",
                     "local-ai", "local-ai/models"):
            response = client.get("/api/" + path, headers=viewer, params={"demo": 1})
            assert response.status_code == 200, path
            body = response.json()
            if path == "fleet":
                assert body["devices"] and all(not d["wol_eligible"] and not d["actions"] for d in body["devices"])
                assert all(not d.get("top_processes") for d in body["devices"])
                assert "updates" not in body["hardware"]
                assert all("updates" not in d.get("helper", {}) for d in body["devices"])
            if path == "fleet/helpers":
                assert body == {}
            if path == "services":
                assert all(not service["actions"] for service in body["services"])
            if path == "telemetry/windows":
                assert body["cpu_percent"] and not body["top_processes"] and "updates" not in body
            if path == "local-ai":
                assert body["history"]
                assert not body["models"]["switch_supported"]
            if path == "local-ai/models":
                assert not body["switch_supported"]
        assert client.app.state.token_store.get_24h_summary("demo")["samples_24h"] == 0


def test_viewer_live_status_and_counters(roles: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/metrics":
            return httpx.Response(200, text="llamacpp:predicted_tokens_total 42\n"
                                            "llamacpp:draft_tokens_total 500\n"
                                            "llamacpp:draft_tokens_accepted 400")
        if request.url.path == "/slots":
            return httpx.Response(200, json=[{"id": 0, "is_processing": True, "n_past": 987, "n_ctx": 4096}])
        if request.url.path == "/props":
            return httpx.Response(200, json={"model_path": "fixture.gguf"})
        return httpx.Response(200, json={})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(backend), **kw))
    monkeypatch.setattr("nodehq.services.telemetry.collect_host_telemetry", lambda: {})
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "BackendState": "Running", "Self": {"ID": "lab", "HostName": "lab", "Online": True}, "Peer": {},
    })
    monkeypatch.setattr("nodehq.services.fleet._local_config", lambda: {})
    monkeypatch.setattr("nodehq.main.get_windows_telemetry", lambda **kw: {
        "cpu_percent": 31, "top_processes": [{"name": "private"}], "warnings": ["private path"],
    })
    cfg = replace(roles, llama_server_url="http://example.invalid", local_llm_configured=True)
    with make_client(cfg) as client:
        headers = {"X-API-Token": cfg.viewer_token}
        assert client.get("/api/fleet", headers=headers).json()["mode"] == "live"
        assert client.get("/api/fleet/helpers", headers=headers).status_code == 200
        telemetry = client.get("/api/telemetry/windows", headers=headers)
        assert telemetry.json()["cpu_percent"] == 31 and "private" not in telemetry.text
        store = client.app.state.token_store
        record = Mock(wraps=store.record_cumulative)
        monkeypatch.setattr(store, "record_cumulative", record)
        snapshot = client.get("/api/local-ai", headers=headers).json()
        assert snapshot["reachable"]
        assert_viewer_payload(snapshot)
        record.assert_not_called()
        assert snapshot["slots"]["items"][0]["state"] == "generating"
        admin = client.get("/api/local-ai", headers={"X-API-Token": cfg.api_token}).json()
        assert admin["reachable"] and admin["performance"]["draft_total"] == 500
        assert admin["slots"]["items"][0]["tokens_used"] == 987
        record.assert_called_once()


def _concrete_route_path(template: str) -> str:
    return re.sub(r"\{(\w+):[^}]+\}", r"{\1}", template).format(
        device_id="lab", session_name="dev", id="test", service_id="local-ai", transfer_id="a" * 32, clip_id="test", index=0, path="app.js",
    )


def test_viewer_denied_every_write_and_socket(roles: Settings, viewer: dict[str, str],
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Viewer write reached a live adapter")

    for target in (
        "subprocess.run", "nodehq.main.capture_live_screen",
        "nodehq.services.v2_hub.apply_macos_pointer_event",
        "nodehq.services.v2_services._default_udp_sender",
        "nodehq.services.v2_hub.NodeHQV2Manager._live_speedtest",
        "nodehq.services.terminal.TerminalManager.send_key",
        "nodehq.services.local_ai.LocalAITelemetryService.record_speedtest",
    ):
        monkeypatch.setattr(target, forbidden)

    app = create_app(roles)

    # Also check new handlers outside /api and the existing terminal path.
    @app.patch("/settings")
    def settings_write() -> None:
        pytest.fail("Viewer reached settings")

    @app.websocket("/ws/screen")
    async def screen(socket: WebSocket) -> None:
        pytest.fail("Viewer reached a control socket")

    headers = {**viewer, "Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for route in app.routes:
            if isinstance(route, Mount):
                continue  # StaticFiles only.
            path = _concrete_route_path(route.path)
            if isinstance(route, WebSocketRoute):
                denied_socket(client, path, headers)
                denied_socket(client, path + "?demo=0", headers)
                denied_socket(client, path + "?demo=1", headers)
                denied_socket(client, path + "?demo=invalid", headers)
                continue
            for method in route.methods - {"GET", "HEAD", "OPTIONS"}:
                for demo in ("", "?demo=0", "?demo=1"):
                    # Neither body validation nor missing handler parameters should win.
                    result = client.request(method, path + demo, headers=headers, content=b"{")
                    assert result.status_code == 403, (method, path + demo)
                    assert result.json()["detail"] == "View only access"
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            for path in ("/api/health", "/api/fleet", "/api/fleet/helpers", "/api/alerts/ack",
                         "/api/jobs/stop", "/static/app.js"):
                result = client.request(method, path, headers=headers)
                assert result.status_code == 403, (method, path)
                assert result.json()["detail"] == "View only access"
        assert client.post("/api/clipboard?demo=1", headers=headers, json={"text": "sample"}).status_code == 403
        assert app.state.v2.get_clipboard(True)["latest"] is None


def test_every_route_enforces_viewer_and_device_allowlist(roles: Settings, viewer: dict[str, str],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit every registered route against both viewer role and device allowlist policies."""
    monkeypatch.setenv("NODEHQ_ENABLE_DOCS", "1")
    monkeypatch.delenv("TAILSCALE_ALLOWED_DEVICES", raising=False)
    monkeypatch.delenv("TAILSCALE_VIEWER_USERS", raising=False)
    monkeypatch.delenv("NODEHQ_VIEWER_TOKEN", raising=False)
    defaults = load_settings()
    assert defaults.tailscale_allowed_devices == ()
    assert defaults.tailscale_viewer_users == ()
    assert defaults.viewer_token == ""

    app = create_app(roles)
    headers = {**viewer, "Origin": ORIGIN}
    # Keep the policy oracle independent of the middleware under test.
    assert PUBLIC_READS == {"/", "/api/health", "/favicon.ico", "/og.jpg"}
    assert VIEWER_READS == {
        "/", "/api/auth/me", "/api/meta", "/api/fleet", "/api/fleet/helpers", "/api/fleet/topology",
        "/api/services", "/api/telemetry/windows", "/api/local-ai", "/api/local-ai/models",
    }
    allowed_viewer_gets = PUBLIC_READS | VIEWER_READS | {"/static/{path:path}"}
    seen_routes: set[tuple[str, str]] = set()
    with TestClient(app, base_url=ORIGIN) as client:
        for route in app.routes:
            if isinstance(route, Mount):
                continue
            path = _concrete_route_path(route.path)
            if isinstance(route, WebSocketRoute):
                seen_routes.add(("WS", route.path))
                denied_socket(client, path, headers)
                continue
            for method in sorted(route.methods):
                seen_routes.add((method, route.path))
                if method == "GET" and route.path in allowed_viewer_gets:
                    response = client.get(path, headers=headers, params={"demo": 1})
                    assert response.status_code == 200, (method, route.path)
                    if path.startswith("/api/"):
                        assert_viewer_payload(response.json())
                elif method == "HEAD" and route.path in (PUBLIC_READS | {"/static/{path:path}"}):
                    response = client.head(path, headers=headers)
                    assert response.status_code == 200, (method, route.path)
                else:
                    for demo in (0, 1):
                        response = client.request(method, path, headers=headers, params={"demo": demo},
                                                  follow_redirects=False)
                        assert response.status_code == 403, (method, route.path, demo)
                        if method != "HEAD":
                            assert response.json() == {"detail": "View only access"}
            # Every route must also reject mutating methods from a viewer.
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                response = client.request(method, path, headers=headers, content=b"{")
                assert response.status_code == 403, (method, route.path)
                assert response.json() == {"detail": "View only access"}
    assert len(seen_routes) >= 40

    # When TAILSCALE_ALLOWED_DEVICES is configured, every route fails closed for unlisted devices.
    restricted = replace(roles, tailscale_allowed_devices=(IP4,))
    admin_unlisted = {**SERVE, "X-Forwarded-For": OTHER, "X-API-Token": roles.api_token}
    with make_client(restricted) as client:
        for route in client.app.routes:
            if isinstance(route, Mount):
                continue
            path = _concrete_route_path(route.path)
            if isinstance(route, WebSocketRoute):
                denied_socket(client, path, admin_unlisted)
                continue
            for method in sorted(route.methods):
                response = client.request(method, path, headers=admin_unlisted, follow_redirects=False)
                assert response.status_code == 403, (method, route.path)
                if method != "HEAD":
                    assert response.json() == {"detail": "Device not in allowlist"}


def test_viewer_denied_privileged_reads(roles: Settings, viewer: dict[str, str],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NODEHQ_ENABLE_DOCS", "1")
    app = create_app(roles)

    @app.get("/future")
    def future_read() -> None:
        pytest.fail("New read exposed without opt-in")

    with TestClient(app, base_url=ORIGIN) as client:
        for path in ("/api/files/list", "/api/files/preview?path=notes.txt", "/api/files/download?path=notes.txt",
                     "/api/clipboard?reveal=sample", "/api/transfers/sample", "/api/terminal/sessions",
                     "/api/screen/info", "/api/screen/snapshot", "/api/settings", "/api/fleet/private",
                     "/api/fleet/", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json", "/future"):
            for demo in (0, 1):
                url = path + ("&" if "?" in path else "?") + f"demo={demo}"
                response = client.get(url, headers=viewer, follow_redirects=False)
                assert response.status_code == 403, path
                assert response.json() == {"detail": "View only access"}
        assert client.head("/api/files/download?path=notes.txt", headers=viewer).status_code == 403


def test_admin_precedence_and_token_scope(roles: Settings) -> None:
    with make_client(roles) as client:
        login = {"Tailscale-User-Login": ADMIN.upper(), "Origin": ORIGIN}
        for headers in (login, {"X-API-Token": roles.api_token}, {"Authorization": "Bearer " + roles.api_token}):
            assert client.get("/api/auth/me", headers=headers).json() == {"role": "admin", "read_only": False}
            assert client.get("/api/files/download?path=notes.txt", headers=headers).content.startswith(b"hello")
            assert client.post("/api/clipboard", headers=headers, json={"text": "sample"}).is_success
            with client.websocket_connect("ws://localhost/ws/terminal?demo=1", headers=headers) as ws:
                assert ws.receive_json()["type"] == "attached"
        # A dedicated viewer token remains scoped even on an operator's Serve connection.
        scoped = {**login, "X-API-Token": roles.viewer_token}
        assert client.get("/api/auth/me", headers=scoped).json()["role"] == "viewer"
        assert client.get("/api/clipboard", headers=scoped).status_code == 403
        assert client.post("/api/clipboard", headers={"Tailscale-User-Login": ADMIN}).status_code == 403


def test_demo_roles_and_device_denial_leave_host_untouched(roles: Settings, tmp_path: Path,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    log = tmp_path / "demo-audit.jsonl"
    cfg = replace(roles, demo_mode=True, audit_log=log, terminal_mode="tmux",
                  windows_agent_hostname="private-machine", local_llm_label="private-model")
    with make_client(cfg) as client:
        viewer = {"X-API-Token": cfg.viewer_token}
        assert client.get("/api/auth/me?demo=0", headers=viewer).json() == {"role": "viewer", "read_only": True}
        assert client.get("/api/fleet?demo=0", headers=viewer).json()["mode"] == "demo"
        assert "private-model" not in client.get("/api/meta", headers=viewer).text
        assert "private-machine" not in client.get("/api/telemetry/windows", headers=viewer).text
        assert client.post("/api/fleet/wol?demo=0", headers=viewer, json={"device_id": "windows-pc"}).status_code == 403
        denied_socket(client, "/ws/terminal?demo=1", viewer)
    with make_client(replace(cfg, hosted_demo=True)) as client:
        assert client.get("/api/auth/me").json() == {"role": "demo", "read_only": True}
        assert "private-machine" not in client.get("/api/telemetry/windows").text
        assert client.post("/api/clipboard", headers={"X-API-Token": cfg.api_token}).status_code == 403
    with make_client(replace(cfg, hosted_demo=True, tailscale_allowed_devices=(IP4,)), OTHER) as client:
        assert client.get("/api/health").status_code == 403
        denied_socket(client, "/ws/terminal", {})
    assert "auth.device" in capsys.readouterr().err
    assert not cfg.fleet_db_path.exists() and not log.exists()
    assert not (cfg.file_browser_root / ".nodehq_staging").exists()


def test_local_preview_reports_simulated_write_access(roles: Settings) -> None:
    cfg = replace(roles, demo_mode=True, allow_no_auth=True, api_token="", viewer_token="",
                  tailscale_allowed_users=(), tailscale_viewer_users=())
    with make_client(cfg) as client:
        assert client.get("/api/auth/me").json() == {"role": "demo", "read_only": False}
        assert client.get("/api/auth/me", headers={"Tailscale-User-Login": VIEWER}).status_code == 403
        assert client.get("/api/meta", headers=SERVE).status_code == 403


@pytest.mark.parametrize("header, prefix", [("X-API-Token", ""), ("Authorization", "Bearer ")])
def test_rotated_viewer_token_never_inherits_admin_login(roles, header, prefix):
    login = {**SERVE, "Tailscale-User-Login": ADMIN}
    old = {**login, header: prefix + roles.viewer_token}
    with make_client(roles) as client:
        assert client.get("/api/auth/me", headers=old).json()["role"] == "viewer"
    rotated = replace(roles, viewer_token=secrets.token_urlsafe())
    with make_client(rotated) as client:
        assert client.get("/api/auth/me", headers=login).json()["role"] == "admin"
        current = {**login, header: prefix + rotated.viewer_token}
        assert client.get("/api/auth/me", headers=current).json()["role"] == "viewer"
        for headers in (old, {**login, header: prefix}, [*old.items(), (header, prefix + rotated.api_token)]):
            assert client.get("/api/auth/me", headers=headers).status_code == 401
            assert client.post("/api/clipboard", headers=headers, json={"text": "sample"}).status_code == 401
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("ws://localhost/ws/terminal?demo=1", headers=old):
                pytest.fail("Rotated token admitted to terminal")
        assert closed.value.code == 4401


def test_device_audit_rotation_and_validated_client_ip(roles, tmp_path, monkeypatch):
    log = tmp_path / "access.jsonl"
    log.touch(mode=0o644)
    monkeypatch.setattr("nodehq.audit.AUDIT_MAX_BYTES", 256)
    monkeypatch.setattr("nodehq.audit.AUDIT_BACKUPS", 2)
    cfg = replace(roles, tailscale_allowed_devices=(IP4,), audit_log=log)
    with make_client(cfg) as client:
        for value in [OTHER] * 6 + [EXPANDED, IP6 + "%scope", "untrusted, " + IP4]:
            headers = {**SERVE, "X-Forwarded-For": value}
            assert client.get("/api/health", headers=headers).status_code == 403
    files = sorted(tmp_path.glob("access.jsonl*"))
    assert files == [log, tmp_path / "access.jsonl.1", tmp_path / "access.jsonl.2"]
    assert all(p.stat().st_mode & 0o777 == 0o600 and p.stat().st_size <= 256 for p in files)
    assert [json.loads(p.read_text())["client_ip"] for p in files] == [None, None, IP6]
    assert all("scope" not in p.read_text() and "untrusted" not in p.read_text() for p in files)


def test_documented_docker_probe_and_serve_allowlist(roles):
    readme = (Path(__file__).parents[1] / "README.md").read_text()
    devices = (IP4, IP6, "127.0.0.1")
    assert "TAILSCALE_ALLOWED_DEVICES=" + ",".join(devices) in readme
    with make_client(replace(roles, tailscale_allowed_devices=devices)) as client:
        # The image probes the internal listener, or the public port with forwarding disabled.
        for port in (18840, 8840):
            assert client.get(f"http://127.0.0.1:{port}/api/health").status_code == 200
        forwarded = {**SERVE, "X-Forwarded-For": IP4, "Tailscale-User-Login": VIEWER}
        assert client.get("/api/auth/me", headers=forwarded).json()["role"] == "viewer"
        assert client.get("/api/meta").status_code == 401
        assert client.get("/api/health", headers={**SERVE, "X-Forwarded-For": OTHER}).status_code == 403
        assert client.get("/api/health", headers=SERVE).status_code == 403
    with make_client(replace(roles, tailscale_allowed_devices=(IP4,))) as client:
        assert client.get("http://127.0.0.1:18840/api/health").status_code == 403
    for peer in ("192.0.2.1", "192.0.2.3"):
        with make_client(replace(roles, tailscale_allowed_devices=devices), peer) as client:
            assert client.get("/api/auth/me", headers=forwarded).status_code == 403


def assert_viewer_payload(payload):
    # Assert the complete public schema, independently of the implementation.
    if "performance" in payload:
        assert payload.keys() <= {
            "mode", "telemetry_label", "reachable", "status", "backend", "server_url", "updated_at",
            "error", "progress_state", "last_progress_at", "idle_seconds", "hardware", "model",
            "performance", "slots", "history", "models", "configured", "label",
        }
        assert payload["model"].keys() <= {"name", "accelerator", "quant", "ctx_pct"}
        assert payload["hardware"].keys() <= {
            "source", "host", "chip", "instance_id", "generation", "observed_at", "fresh_ms", "pending",
            "unavailable", "unified_mem_used_gb", "unified_mem_total_gb", "unified_mem_pct",
            "memory_pressure_level", "memory_pressure_free_pct", "swap_used_gb", "swap_total_gb",
            "swap_percent", "thermal_state", "cpu_temp_c", "system_temp_c", "gpu_temp_c", "cpu_load_pct",
            "gpu_load_pct", "gpu_status", "gpu_memory_type", "vram_used_mb", "vram_total_mb",
            "ane_status", "metal_active", "smart_status", "smart_warnings",
        }
        perf = payload["performance"]
        rates = {"gen_tps", "prompt_tps", "peak_tps", "draft_accept_pct"}
        assert perf.keys() <= rates | {"baseline_tps", "speedup_x", "ttft_ms", "metrics_source", "measured_at",
                                       "note", "metrics_filled", "metrics_sources", "metrics_measured_at"}
        for key in ("metrics_sources", "metrics_measured_at", "metrics_filled"):
            assert set(perf.get(key, ())) <= rates
        assert payload["slots"].keys() <= {"active", "total", "queued", "items"}
        for slot in payload["slots"]["items"]:
            assert slot.keys() <= {"id", "state", "task", "gen_tps", "draft_accept_pct"}
        for point in payload["history"]:
            assert point.keys() <= {"ts", "gen_tps", "prompt_tps", "draft_accept_pct", "gpu_pct",
                                    "mem_used_gb", "source"}
    if "models" in payload:
        block = payload["models"] if "performance" in payload else payload
        assert block.keys() <= {"active_model_id", "models", "switch_supported", "note"}
        assert block["switch_supported"] is False
        for model in block["models"]:
            assert model.keys() <= {"id", "name", "label", "quant", "est_tps"}

    # Also catch usage fields copied to unrelated dashboard endpoints.
    private = {"ctx_used", "ctx_total", "n_ctx", "draft_accepted", "draft_total",
               "samples_24h", "window_hours"}

    def check_keys(value):
        if isinstance(value, dict):
            for key, child in value.items():
                assert key not in private and not re.search(r"token|usd|cost|spend", key, re.I), key
                check_keys(child)
        elif isinstance(value, list):
            for item in value:
                check_keys(item)

    check_keys(payload)


def test_viewer_only_usage_stays_private(roles):
    cfg = replace(roles, api_token="", tailscale_allowed_users=())
    headers = {"X-API-Token": cfg.viewer_token}
    with make_client(cfg) as client:
        for samples in (False, True):
            if samples:
                client.app.state.token_store.record_delta("live", 30, 12)
            snapshot = client.get("/api/local-ai", headers=headers)
            assert snapshot.status_code == 200
            assert_viewer_payload(snapshot.json())
            assert client.get("/api/local-ai/tokens-24h", headers=headers).status_code == 403


@pytest.mark.parametrize("demo", [0, 1])
def test_viewer_cannot_read_ai_usage(roles, viewer, demo):
    admin = {"X-API-Token": roles.api_token}
    params = {"demo": demo}
    with make_client(roles) as client:
        store = client.app.state.token_store
        store.record_delta("live", 1234567, 7654321)
        usage_path = "/api/local-ai/tokens-24h"
        original = client.get("/api/local-ai", headers=admin, params=params).json()
        summary = original["token_usage_24h"]
        assert summary["total_tokens_24h"] > 0 and summary["cloud_saved_usd_24h"] > 0
        if not demo:
            assert summary["total_tokens_24h"] == 8888888
        assert client.get(usage_path, headers=admin, params=params).json() == summary
        denied = client.get(usage_path, headers=viewer, params=params)
        assert denied.status_code == 403 and denied.json() == {"detail": "View only access"}
        for path in ("/api/local-ai", "/api/local-ai/models", "/api/auth/me", "/api/meta", "/api/health"):
            response = client.get(path, headers=viewer, params=params)
            assert response.status_code == 200, path
            assert_viewer_payload(response.json())
        for path in ("/", "/static/index.html"):
            page = client.get(path, headers=viewer, params=params)
            assert page.status_code == 200 and "token_usage" not in page.text
            for key in ("prompt_tokens_24h", "gen_tokens_24h", "total_tokens_24h", "cloud_saved_usd_24h"):
                assert str(summary[key]) not in page.text
        denied_socket(client, f"/ws/terminal?demo={demo}", viewer)
        # A viewer must not mutate the shared chart history or demo model catalog.
        after = client.get("/api/local-ai", headers=admin, params=params).json()
        if demo:
            assert after["history"][0]["ctx_used"] > 0
            assert after["models"]["models"][0]["ctx_total"] > 0
            assert after["performance"]["draft_accepted"] > 0
        else:
            assert after["token_usage_24h"] == summary


def test_viewer_demo_polling_does_not_seed_or_increment_usage(roles):
    cfg = replace(roles, demo_mode=True)
    headers = {"X-API-Token": cfg.viewer_token}
    with make_client(cfg) as client:
        store = client.app.state.token_store
        for _ in range(3):
            snap = client.get("/api/local-ai", headers=headers).json()
            assert snap["history"] and snap["performance"]["gen_tps"] > 0
            assert_viewer_payload(snap)
            assert client.get("/api/local-ai/tokens-24h", headers=headers).status_code == 403
        assert store.get_24h_summary("demo")["samples_24h"] == 0
        client.get("/api/local-ai", headers={"X-API-Token": cfg.api_token}).raise_for_status()
        before = store.get_24h_summary("demo")
        assert before["total_tokens_24h"] > 0
        client.app.state.local_ai.get_demo_snapshot(now=snap["updated_at"] + 3, record_usage=False)
        assert store.get_24h_summary("demo") == before


@pytest.mark.parametrize("configured", [IP4, "::ffff:" + IP4])
def test_ipv4_mapped_devices(roles, configured):
    mapped = "::ffff:" + IP4
    cfg = replace(roles, tailscale_allowed_devices=(configured,))
    direct = replace(cfg, host="0.0.0.0", allow_non_loopback=True)
    token = {"X-API-Token": cfg.api_token}
    for peer in (mapped, IP4):
        with make_client(direct, peer) as client:
            assert client.get("/api/meta", headers=token).status_code == 200
            assert client.get("/api/meta", headers={**SERVE, "Tailscale-User-Login": ADMIN}).status_code == 403
    assert replace(cfg, tailscale_allowed_devices=(IP4, mapped)).tailscale_allowed_devices == (IP4,)
    with make_client(cfg) as client:
        headers = {**SERVE, **token, "X-Forwarded-For": mapped}
        assert client.get("/api/meta", headers=headers).status_code == 200
        with client.websocket_connect("ws://localhost/ws/terminal?demo=1", headers=headers) as ws:
            assert ws.receive_json()["mode"] == "demo"
        for invalid in ("::ffff:" + OTHER, mapped + "%eth0", mapped + ", " + OTHER):
            headers["X-Forwarded-For"] = invalid
            assert client.get("/api/health", headers=headers).status_code == 403
            denied_socket(client, "/ws/terminal", headers)


def test_viewer_ai_rejects_unreviewed_fields(roles, monkeypatch):
    with make_client(roles) as client:
        extra = {"unreviewed": 123}
        catalog = {**extra, "active_model_id": "demo", "switch_supported": True,
                   "models": [{"id": "demo", "label": "Demo", **extra}]}
        data = {
            **extra, "mode": "demo", "hardware": {"chip": "Example", **extra},
            "model": {"name": "Example", **extra}, "history": [{"ts": 1, **extra}],
            "slots": {"active": 1, "items": [{"id": 1, **extra}], **extra},
            "performance": {"gen_tps": 21, "metrics_filled": ["gen_tps", "unreviewed"],
                            "metrics_sources": {"gen_tps": "cached", **extra},
                            "metrics_measured_at": {"gen_tps": 1, **extra}, **extra},
        }

        async def snapshot(**kwargs):
            return dict(data)

        monkeypatch.setattr(client.app.state.local_ai, "get_snapshot", snapshot)
        monkeypatch.setattr(client.app.state.v2, "get_models", lambda demo: catalog)
        headers = {"X-API-Token": roles.viewer_token}
        models = {"active_model_id": "demo", "switch_supported": False,
                  "models": [{"id": "demo", "label": "Demo"}]}
        assert client.get("/api/local-ai/models?demo=1", headers=headers).json() == models
        assert client.get("/api/local-ai?demo=1", headers=headers).json() == {
            "mode": "demo", "hardware": {"chip": "Example"}, "configured": True,
            "label": "Local AI", "models": models, "model": {"name": "Example"},
            "history": [{"ts": 1}], "slots": {"active": 1, "items": [{"id": 1}]},
            "performance": {"gen_tps": 21, "metrics_filled": ["gen_tps"],
                            "metrics_sources": {"gen_tps": "cached"}, "metrics_measured_at": {"gen_tps": 1}},
        }
        admin = {"X-API-Token": roles.api_token}
        original = client.get("/api/local-ai?demo=1", headers=admin).json()
        assert original["models"]["switch_supported"] and original["models"]["models"][0]["unreviewed"] == 123
        assert original["hardware"]["unreviewed"] == 123


@pytest.mark.parametrize("peer", ["127.0.0.1", "::ffff:127.0.0.1"])
def test_docker_probe_does_not_admit_incomplete_forwarding(roles, peer):
    cfg = replace(roles, tailscale_allowed_devices=("127.0.0.1", IP4))
    with make_client(cfg, peer) as client:
        token = {"X-API-Token": cfg.api_token}
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/auth/me", headers=token).json()["role"] == "admin"
        for fields in (
            [("X-Forwarded-For", OTHER)],
            [("X-Forwarded-Proto", "http"), ("X-Forwarded-For", IP4)],
            [("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "https"), ("X-Forwarded-For", OTHER)],
            [("Forwarded", "for=" + OTHER)],
            [("Tailscale-User-Login", ADMIN)],
        ):
            headers = httpx.Headers([*token.items(), *fields])
            assert client.get("/api/health", headers=headers).status_code == 403
            assert client.get("/api/auth/me", headers=headers).status_code == 403
            denied_socket(client, "/ws/terminal?demo=1", headers)
