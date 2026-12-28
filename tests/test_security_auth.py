from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nodehq.config import Settings, load_settings
from nodehq.main import create_app
from nodehq.security import verify_tailscale_user
from nodehq.services.terminal import TerminalManager


def _make_auth_client(
    tmp_root: Path,
    tmp_path: Path,
    allowed_users: tuple[str, ...],
    allowed_origins: tuple[str, ...] = (),
    allow_no_auth: bool = False,
) -> TestClient:
    cfg = Settings(
        host="127.0.0.1",
        port=8765,
        tailscale_allowed_users=allowed_users,
        api_token="",
        demo_mode=True,
        llama_server_url="http://127.0.0.1:8080",
        file_browser_root=tmp_root,
        terminal_mode="sandbox",
        screen_vnc_url="",
        screen_vnc_label="VNC",
        allowed_origins=allowed_origins,
        fleet_db_path=tmp_path / "auth_test.db",
        allow_no_auth=allow_no_auth,
    )
    return TestClient(create_app(cfg), base_url="http://localhost")


def test_p1_default_bind_localhost_and_refuses_non_loopback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NODEHQ_HOST", raising=False)
    monkeypatch.delenv("NODEHQ_ALLOW_NON_LOOPBACK", raising=False)
    cfg = load_settings(dotenv_path=tmp_path / ".env.missing")
    assert cfg.host == "127.0.0.1"

    monkeypatch.setenv("NODEHQ_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="non-loopback"):
        load_settings(dotenv_path=tmp_path / ".env.missing")


def test_p1_fail_closed_503_when_allowlist_empty_without_override(tmp_root: Path, tmp_path: Path) -> None:
    client = _make_auth_client(tmp_root, tmp_path, allowed_users=(), allow_no_auth=False)
    r = client.get("/api/fleet?demo=1")
    assert r.status_code == 503


def test_p1_loopback_peer_verification_rejects_remote_ip(tmp_root: Path, tmp_path: Path) -> None:
    cfg = Settings(
        host="127.0.0.1",
        port=8765,
        tailscale_allowed_users=("owner@example.com",),
        api_token="",
        demo_mode=True,
        llama_server_url="http://127.0.0.1:8080",
        file_browser_root=tmp_root,
        terminal_mode="sandbox",
        screen_vnc_url="",
        screen_vnc_label="VNC",
        allowed_origins=(),
        fleet_db_path=tmp_path / "peer.db",
    )
    ok_remote, code_remote, _ = verify_tailscale_user(
        {"Tailscale-User-Login": "owner@example.com"}, cfg, peer_host="100.64.0.99"
    )
    assert ok_remote is False
    assert code_remote == 403

    ok_local, code_local, _ = verify_tailscale_user(
        {"Tailscale-User-Login": "owner@example.com"}, cfg, peer_host="127.0.0.1"
    )
    assert ok_local is True
    assert code_local == 200


def test_p1_tailscale_user_login_allowlist_missing_wrong_and_allowed(tmp_root: Path, tmp_path: Path) -> None:
    client = _make_auth_client(tmp_root, tmp_path, allowed_users=("owner@example.com",))

    assert client.get("/api/fleet?demo=1").status_code == 401
    assert client.get("/api/fleet?demo=1", headers={"Tailscale-User-Login": "intruder@example.com"}).status_code == 403
    r_ok = client.get("/api/fleet?demo=1", headers={"Tailscale-User-Login": "Owner@Example.com"})
    assert r_ok.status_code == 200


def test_p1_websocket_strict_origin_missing_disallowed_and_allowed(tmp_root: Path, tmp_path: Path) -> None:
    client = _make_auth_client(
        tmp_root,
        tmp_path,
        allowed_users=("owner@example.com",),
        allowed_origins=("https://mac-studio.tailnet.ts.net",),
    )

    # Missing Origin header rejected with 4403
    with pytest.raises(WebSocketDisconnect) as exc_missing_origin:
        with client.websocket_connect(
            "ws://localhost/ws/terminal?session=local-ai",
            headers={"Tailscale-User-Login": "owner@example.com"},
        ):
            pass
    assert exc_missing_origin.value.code == 4403

    # Disallowed Origin rejected with 4403
    with pytest.raises(WebSocketDisconnect) as exc_origin:
        with client.websocket_connect(
            "ws://localhost/ws/terminal?session=local-ai",
            headers={
                "Tailscale-User-Login": "owner@example.com",
                "Origin": "https://evil.example.net",
            },
        ):
            pass
    assert exc_origin.value.code == 4403

    # Normalized default port (:443) matches https://mac-studio.tailnet.ts.net
    with client.websocket_connect(
        "ws://localhost/ws/terminal?session=local-ai",
        headers={
            "Tailscale-User-Login": "owner@example.com",
            "Origin": "https://mac-studio.tailnet.ts.net:443",
        },
    ) as ws:
        msg = ws.receive_json()
        assert msg["type"] == "attached"


def test_p1_tmux_refused_without_allowlist() -> None:
    with pytest.raises(ValueError, match="TAILSCALE_ALLOWED_USERS"):
        TerminalManager(mode="tmux", allowlist_configured=False)


def test_p2_mutating_post_rejects_cross_origin(tmp_root: Path, tmp_path: Path) -> None:
    client = _make_auth_client(tmp_root, tmp_path, allowed_users=("owner@example.com",))
    r = client.post(
        "/api/terminal/sessions",
        json={"name": "evil"},
        headers={
            "Tailscale-User-Login": "owner@example.com",
            "Origin": "https://attacker.example",
        },
    )
    assert r.status_code == 403


def test_serve_boundary_and_alternative_credentials(settings, monkeypatch):
    from dataclasses import replace
    from nodehq import __version__

    cfg = replace(settings, allow_no_auth=False, api_token="automation-fixture",
                  tailscale_allowed_users=("operator@example.test",), allowed_origins=("https://extra.example",))
    monkeypatch.delenv("NODEHQ_TESTING")
    url = "https://node.example.ts.net"
    identity = {"Tailscale-User-Login": "operator@example.test", "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "100.64.0.5", "Origin": url, "Host": "node.example.ts.net"}
    app = create_app(cfg)
    local = TestClient(app, client=("127.0.0.1", 12345), base_url="http://127.0.0.1")
    assert local.get("/api/meta", headers=identity).json()["version"] == __version__
    assert local.post("/api/clipboard", headers=identity, json={"text": "hello"}).status_code == 200
    with local.websocket_connect("ws://localhost/ws/terminal?demo=1", headers=identity) as ws:
        assert ws.receive_json()["mode"] == "demo"
    remote = TestClient(app, client=("100.64.0.5", 12345), base_url="http://127.0.0.1")
    assert remote.get("/api/meta", headers=identity).status_code == 403

    serve_headers = {"Host": "node.example.ts.net", "X-Forwarded-Proto": "https"}
    assert local.get("/api/meta", headers=serve_headers).status_code == 401
    for headers in ({"Authorization": "Bearer automation-fixture"}, {"X-API-Token": cfg.api_token}):
        headers.update(serve_headers)
        assert local.get("/api/meta", headers=headers).status_code == 200
        assert local.post("/api/clipboard", headers=headers, json={"text": "fixture"}).status_code == 200
        assert remote.get("/api/meta", headers=headers).status_code == 403
        # Starlette resolves relative WebSocket URLs against testserver.
        with local.websocket_connect("ws://127.0.0.1/ws/terminal?demo=1", headers=headers) as ws:
            assert ws.receive_json()["mode"] == "demo"
    with pytest.raises(WebSocketDisconnect) as untrusted:
        with local.websocket_connect("ws://testserver/ws/terminal", headers={"X-API-Token": cfg.api_token}):
            pass
    assert untrusted.value.code == 4403
    assert local.get("/api/meta").status_code == 401
    assert local.get("/api/meta", headers=[(b"x-api-token", b"\xff")]).status_code == 401
    assert local.get("/api/meta?token=automation-fixture", headers=identity).status_code == 401
    with pytest.raises(WebSocketDisconnect) as error:
        with local.websocket_connect("ws://localhost/ws/terminal?token=automation-fixture", headers=identity):
            pass
    assert error.value.code == 4401

    for host in (None, "", "unknown", "testclient"):
        assert verify_tailscale_user(identity, cfg, peer_host=host)[1] == 403


def test_token_only_authenticated_bind(settings):
    from dataclasses import replace

    cfg = replace(settings, allow_no_auth=False, allow_non_loopback=True, host="100.64.0.2",
                  api_token="automation-fixture")
    client = TestClient(create_app(cfg), base_url="http://100.64.0.2", client=("100.64.0.3", 9000))
    assert client.get("/api/meta", headers={"X-API-Token": cfg.api_token}).status_code == 200
    assert client.get("/api/meta", headers={"Tailscale-User-Login": "someone"}).status_code == 403


def test_no_auth_requires_configured_and_actual_loopback(monkeypatch):
    from nodehq.__main__ import main
    from unittest.mock import Mock

    monkeypatch.setenv("NODEHQ_ALLOW_NO_AUTH", "1")
    monkeypatch.setenv("NODEHQ_DEMO", "1")
    monkeypatch.setenv("NODEHQ_ALLOW_NON_LOOPBACK", "1")
    monkeypatch.setenv("NODEHQ_HOST", "0.0.0.0")
    with pytest.raises(ValueError, match="non-loopback"):
        load_settings()
    monkeypatch.setenv("NODEHQ_HOST", "127.0.0.1")
    serve = Mock()
    monkeypatch.setattr("uvicorn.run", serve)
    with pytest.raises(ValueError, match="non-loopback"):
        main(["--host", "0.0.0.0"])
    serve.assert_not_called()
    main([])
    assert serve.call_args.kwargs["proxy_headers"] is False
    assert serve.call_args.kwargs["host"] == "127.0.0.1"


@pytest.mark.parametrize("origin", ["https://[", "http://localhost:invalid", "http://localhost/path",
                                    "http://operator@testserver", "", "null"])
def test_malformed_origins(client, origin):
    assert client.post("/api/clipboard", headers={"Origin": origin}, json={}).status_code == 403
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("ws://localhost/ws/terminal", headers={"Origin": origin}):
            pass
    assert error.value.code == 4403


def test_host_rebinding_and_metadata(settings):
    from dataclasses import replace
    client = TestClient(create_app(settings), base_url="http://localhost")
    bad = {"Host": "arbitrary.example", "Origin": "http://arbitrary.example"}
    assert client.get("/api/meta", headers=bad).status_code == 403
    assert client.post("/api/clipboard", headers=bad, json={}).status_code == 403
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("ws://localhost/ws/terminal", headers=bad):
            pass
    assert error.value.code == 4403

    client = TestClient(create_app(replace(settings, api_token="")), base_url="http://localhost")
    assert client.get("/api/meta").status_code == 503
    assert client.get("/api/health").json() == {"status": "ok"}
    for path in ["/", "/api/health", "/api/meta"]:
        headers = client.get(path).headers
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["x-frame-options"] == "DENY"
        if path.startswith("/api/"):
            assert headers["cache-control"] == "no-store"
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


@pytest.mark.parametrize("header,value", [
    ("Tailscale-User-Login", "operator@example.test"),
    ("Tailscale-User-Name", ""),
    ("Tailscale-Funnel-Request", ""),
    ("X-Forwarded-For", "127.0.0.1"),
    ("X-Forwarded-Proto", "https"),
    ("X-Forwarded-Custom", ""),
    ("Forwarded", "for=127.0.0.1;proto=https"),
    ("Forwarded", ""),
    ("Host", "node.tailnet.ts.net"),
    ("Host", "testserver"),
])
def test_no_auth_preview_rejects_forwarding_on_all_routes(settings, header, value):
    from dataclasses import replace

    cfg = replace(settings, api_token="", allow_no_auth=True, demo_mode=True,
                  terminal_mode="tmux", screen_control_enabled=True)
    client = TestClient(create_app(cfg), base_url="http://localhost")
    assert client.get("/api/meta").json()["screen_control_enabled"] is False
    assert client.get("/api/terminal/sessions?demo=0").json()["mode"] == "demo"
    headers = {header: value}
    for path in ("/", "/api/health", "/api/meta", "/static/app.js"):
        assert client.get(path, headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect("ws://localhost/ws/terminal", headers={"Origin": "http://localhost", **headers}):
            pass
    assert error.value.code == 4403


def test_no_auth_requires_local_transport_even_with_localhost_header(settings):
    from dataclasses import replace

    cfg = replace(settings, allow_no_auth=True, demo_mode=True, api_token="")
    client = TestClient(create_app(cfg), base_url="http://localhost", client=("192.0.2.1", 1234))
    assert client.get("/api/health").status_code == 403


def test_no_auth_requires_explicit_demo_and_supported_launcher(monkeypatch):
    from nodehq.main import app as raw_uvicorn_factory

    monkeypatch.setenv("NODEHQ_ALLOW_NO_AUTH", "1")
    monkeypatch.delenv("DEMO", raising=False)
    monkeypatch.delenv("NODEHQ_DEMO", raising=False)
    with pytest.raises(ValueError, match="NODEHQ_DEMO=1"):
        load_settings()
    # DEMO is the documented short alias for NODEHQ_DEMO.
    monkeypatch.setenv("DEMO", "1")
    assert load_settings().demo_mode and load_settings().allow_no_auth
    monkeypatch.setenv("NODEHQ_DEMO", "1")
    with pytest.raises(ValueError, match="python -m nodehq"):
        raw_uvicorn_factory()
    with pytest.raises(ValueError, match="python -m nodehq"):
        create_app()
    monkeypatch.setenv("NODEHQ_HOST", "0.0.0.0")
    monkeypatch.setenv("NODEHQ_ALLOW_NON_LOOPBACK", "1")
    with pytest.raises(ValueError, match="non-loopback"):
        create_app()


def test_short_aliases_cannot_enable_security_flags(monkeypatch):
    for flag in ("ALLOW_NO_AUTH", "ENABLE_SCREEN_CONTROL"):
        monkeypatch.setenv(flag, "1")
        monkeypatch.setenv("NODEHQ_" + flag, "0")
    cfg = load_settings()
    assert not cfg.allow_no_auth and not cfg.screen_control_enabled


@pytest.mark.parametrize("value", ["a" * 15, "a" * 16 + "é", "\u00a0" + "a" * 16, " " * 16])
def test_bad_configured_token_fails_startup(monkeypatch, value):
    monkeypatch.setenv("NODEHQ_API_TOKEN", value)
    with pytest.raises(ValueError, match="16 ASCII"):
        load_settings()


def test_identity_mutation_requires_origin_or_same_origin_fetch(tmp_root, tmp_path):
    client = _make_auth_client(tmp_root, tmp_path, ("operator@example.test",), ("https://extra.example",))
    identity = {"Tailscale-User-Login": "operator@example.test"}
    for extra, code in [({}, 403), ({"Origin": "http://localhost"}, 200),
                        ({"Sec-Fetch-Site": "cross-site"}, 403), ({"Sec-Fetch-Site": "same-origin"}, 200),
                        ({"Origin": "https://extra.example"}, 200)]:
        assert client.post("/api/clipboard", headers={**identity, **extra}, json={"text": "fixture"}).status_code == code


def test_enabled_documentation_requires_auth_and_scopes_csp(settings, monkeypatch):
    monkeypatch.setenv("NODEHQ_ENABLE_DOCS", "1")
    client = TestClient(create_app(settings), base_url="http://localhost")
    headers = {"X-API-Token": settings.api_token}
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(path).status_code == 401
        res = client.get(path, headers=headers)
        assert res.is_success
        csp = res.headers["content-security-policy"]
        if path != "/openapi.json":
            assert "https://cdn.jsdelivr.net 'unsafe-inline'" in csp
        else:
            assert "cdn.jsdelivr.net" not in csp
    response = client.get("/")
    assert "connect-src 'self';" in response.headers["content-security-policy"]
    assert response.headers["cross-origin-opener-policy"] == "same-origin"
    assert "microphone=()" in response.headers["permissions-policy"]


@pytest.mark.parametrize("value", ["", "true", "false"])
def test_live_funnel_rejected_even_with_valid_credentials(client, value):
    headers = {"Tailscale-Funnel-Request": value, "Origin": "http://localhost"}
    for route in ("/", "/api/health", "/api/meta"):
        assert client.get(route, headers=headers).status_code == 403
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("ws://localhost/ws/terminal", headers=headers):
            pass
    assert closed.value.code == 4403
