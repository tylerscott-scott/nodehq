"""Exercise the authenticated fleet boundary and the outbound helper contract."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import secrets
from threading import Thread
import time
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import httpx
import pytest

from nodehq.helper.__main__ import MetricsServer
from nodehq.helper.metrics import Providers, collect
from nodehq.main import create_app
from nodehq.services import remote_helper as remote


@pytest.fixture
def paired(monkeypatch, tmp_path):
    def configure(url="http://127.0.0.1:8841"):
        token = secrets.token_urlsafe(32)
        path = tmp_path / "devices.local.json"
        data = {"helpers": {"linux-box": {"url": url, "token": token}}}
        path.write_text(json.dumps(data))
        monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
        return token

    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": {"ID": "host", "HostName": "mac-studio", "OS": "macOS"},
        "Peer": {"p": {"ID": "peer", "HostName": "linux-box", "DNSName": "linux-box.tailnet.ts.net",
                       "OS": "linux", "Online": True}},
    })
    return configure


def sample():
    return collect(Providers(lambda: 20, lambda: (8, 16), lambda: None, lambda: (10, 100)))


def test_real_token_poll_and_unpaired_card(client, paired, monkeypatch, caplog):
    # Transport must ignore proxy environment settings.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    with MetricsServer("127.0.0.1", 0, secrets.token_urlsafe(32)) as server:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        token = paired(url)
        server.authorization = f"Bearer {token}".encode()
        worker = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            fleet = client.get("/api/fleet")
            host, peer = fleet.json()["devices"]
            assert "helper" not in host and peer["helper"] == {"state": "pending"}
            stats = client.get("/api/fleet/helpers")
            assert stats.json()["peer"]["state"] == "live"
            assert stats.json()["peer"]["disk"]["total"] > 0
            cached = client.get("/api/fleet")
            assert cached.json()["devices"][1]["helper"] == stats.json()["peer"]
            for response in (fleet, stats, cached, client.get("/api/meta")):
                assert response.status_code == 200
                assert token not in response.text and url not in response.text
            assert token not in caplog.text
            paired(url)  # Rotate without reloading the fleet.
            assert client.get("/api/fleet/helpers").json()["peer"] == {"state": "offline"}
            monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(client.app.state.settings.file_browser_root / "missing.json"))
            assert client.get("/api/fleet/helpers").json() == {}
            assert "helper" not in client.get("/api/fleet").json()["devices"][1]
        finally:
            server.shutdown()
            worker.join(timeout=2)


@pytest.mark.parametrize("url", [
    "http://0.0.0.0", "http://[::]", "http://192.0.2.4", "http://[2001:db8::1]",
    "http://localhost.example.test", "http://example.tailnet.ts.net", "http://127.1",
    "http://2130706433", "http://127.0.0.1@192.0.2.2", "http://user@127.0.0.1",
    "http://[::1%25lo]", "http://[::ffff:192.0.2.1]", "http://127.0.0.1:0",
    "http://127.0.0.1:65536", "http://127.0.0.1/elsewhere", "http://127.0.0.1/?x=1",
    "http://127.0.0.1/#foo", "https://127.0.0.1", "file:///etc", "http://127.0.0.1\n",
])
def test_invalid_pair_never_contacts_network(client, paired, monkeypatch, url):
    send = AsyncMock()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    paired(url)
    assert client.get("/api/fleet").status_code == 200
    assert client.get("/api/fleet/helpers").json() == {"peer": {"state": "offline"}}
    send.assert_not_called()


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]", "100.64.10.11", "[fd7a:115c:a1e0::3]"])
def test_canonical_url(host):
    pair = remote.pairing({"url": f"http://{host}:8841/metrics", "token": secrets.token_urlsafe(32)})
    assert pair.url == f"http://{host.replace('localhost', '127.0.0.1')}:8841/metrics"
    assert pair.token not in repr(pair)


@pytest.mark.parametrize("mode", ["demo", "hosted", "query"])
def test_demo_never_polls(monkeypatch, settings, paired, mode):
    token = paired()
    send = AsyncMock()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    cfg = replace(settings, demo_mode=mode != "query", hosted_demo=mode == "hosted")
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        if mode == "query":
            client.get("/api/fleet")  # Populate real pairings first.
        params = {"demo": int(mode == "query")}
        response = client.get("/api/fleet", params=params)
        assert any(d.get("helper", {}).get("state") == "simulated" for d in response.json()["devices"])
        assert token not in response.text
        assert client.get("/api/fleet/helpers", params=params).json() == {}
        send.assert_not_called()


class Body(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        yield self.data[:10]
        yield self.data[10:]


@pytest.mark.parametrize("failure", [
    "stale", "future", "unauthorized", "timeout", "offline", "redirect", "media", "size", "length",
    "compression", "invalid-json", "leaked-field", "out-of-range", "bad-type", "bad-total", "nan",
    "reason", "version", "missing",
])
def test_preserve_previous_and_recover(client, paired, monkeypatch, failure):
    token = paired()
    calls = []
    bad = False

    async def send(self, request):
        calls.append(request.method)
        assert request.method == "GET" and request.url.path == "/metrics"
        assert request.headers["Authorization"] == f"Bearer {token}"
        headers = {"Content-Type": "application/json; charset=utf-8"}
        data = sample()
        if bad:
            if failure == "stale":
                data["timestamp"] -= 300
            elif failure == "future":
                data["timestamp"] += 300
            elif failure == "unauthorized":
                return httpx.Response(401, stream=Body(token.encode()))
            elif failure == "timeout":
                await asyncio.sleep(1)
            elif failure == "offline":
                raise httpx.ConnectError("offline")
            elif failure == "redirect":
                return httpx.Response(302, headers={"Location": "http://192.0.2.2"}, stream=Body(b""))
            elif failure == "media":
                headers["Content-Type"] = "text/html"
            elif failure == "size":
                return httpx.Response(200, headers=headers, stream=Body(json.dumps(data).encode() + b" " * 4096))
            elif failure == "length":
                headers["Content-Length"] = "99999"
            elif failure == "compression":
                headers["Content-Encoding"] = "gzip"
            elif failure == "invalid-json":
                return httpx.Response(200, headers=headers, stream=Body(b"{"))
            elif failure == "leaked-field":
                data["extra"] = token
            elif failure == "out-of-range":
                data["cpu_pct"] = 101
            elif failure == "bad-type":
                data["ram"]["used"] = True
            elif failure == "bad-total":
                data["disk"]["total"] = 0
            elif failure == "nan":
                data["cpu_pct"] = float("nan")
            elif failure == "reason":
                data["reasons"]["gpu_pct"] = token
            elif failure == "version":
                data["version"] = True
            elif failure == "missing":
                data.pop("gpu_pct")
        return httpx.Response(200, headers=headers, stream=Body(json.dumps(data).encode()))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(remote, "TIMEOUT", 0.05)
    # Expire the poll throttle without changing asyncio's monotonic clock.
    clock = type("Clock", (), {"monotonic": lambda: 3 * len(calls), "time": time.time})
    monkeypatch.setattr(remote, "time", clock)
    assert client.get("/api/fleet").status_code == 200 and not calls
    previous = client.get("/api/fleet/helpers").json()["peer"]
    assert previous["state"] == "live"
    bad = True
    clock.monotonic = lambda: 10
    response = client.get("/api/fleet/helpers")
    expected = "stale" if failure in ("stale", "future") else "offline"
    assert response.json()["peer"] == {**previous, "state": expected}
    assert token not in response.text and len(calls) == 2
    bad = False
    clock.monotonic = lambda: 20
    assert client.get("/api/fleet/helpers").json()["peer"]["state"] == "live"


@pytest.mark.parametrize("name", ["devices.local.json", "custom-pairing.json"])
def test_file_browser_blocks_device_secrets(client, tmp_root, monkeypatch, name):
    path = tmp_root / name
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    token = secrets.token_urlsafe(32)
    path.write_text(json.dumps({"helpers": {"linux-box": {"token": token}}}))
    for verb in ("preview", "download"):
        response = client.get(f"/api/files/{verb}", params={"path": name})
        assert response.status_code == 403 and token not in response.text
