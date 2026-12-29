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


def _config(monkeypatch, keys, host="127.0.0.1"):
    helpers = {key: {"url": f"http://{host}:8841", "token": secrets.token_urlsafe(32)}
               for key in keys}
    monkeypatch.setattr(remote, "local_devices", lambda: {"helpers": helpers})
    return helpers


@pytest.mark.parametrize(("key", "expected"), [
    ("node", ["node"]),  # The other device has this short hostname.
    ("shared", []),
    ("linked", ["other"]),
    ("NODE.EXAMPLE.TEST.", ["other"]),
    ("shared.a.test", ["a"]),
    ("shared.a.test.", ["a"]),
])
def test_unique_pairing_and_dns_root(monkeypatch, key, expected):
    _config(monkeypatch, [key])
    devices = [
        {"id": "other", "hostname": "node.example.test", "lan_id": "linked"},
        {"id": "node", "hostname": "host.example.test"},
        {"id": "a", "hostname": "shared.a.test."},
        {"id": "b", "hostname": "shared.b.test"},
    ]
    stats = remote.HelperStats()
    stats.attach(devices)
    assert [d["id"] for d in devices if "helper" in d] == expected


def test_id_config_wins_and_duplicate_ids_fail_closed(monkeypatch):
    helpers = _config(monkeypatch, ["box", "id"])
    devices = [{"id": "id", "hostname": "box.example.test"}]
    stats = remote.HelperStats()
    stats.attach(devices)
    assert stats.targets["id"] == remote.pairing(helpers["id"])
    stats.attach([{"id": "id", "hostname": name} for name in ("box", "another")])
    assert not stats.targets


@pytest.mark.anyio
@pytest.mark.parametrize(("device_id", "host"), [
    ("local", "100.64.10.11"), ("peer", "100.64.10.12"), ("peer", "[fd7a:115c:a1e0::3]"),
])
async def test_only_current_device_addresses_receive_auth(monkeypatch, device_id, host):
    from nodehq.services import tailscale

    config = _config(monkeypatch, [device_id], host)
    status = {"BackendState": "Running",
              "Self": {"ID": "local", "TailscaleIPs": ["100.64.10.11"]},
              "Peer": {"p": {"ID": "peer", "TailscaleIPs": ["100.64.10.12", "fd7a:115c:a1e0:0::3"]}}}
    monkeypatch.setattr(tailscale, "read_status", lambda: status)
    requests = []

    async def send(self, request):
        requests.append(request.url.host)
        assert request.headers["Authorization"] == "Bearer " + config[device_id]["token"]
        return httpx.Response(200, headers={"Content-Type": "application/json"},
                              stream=Body(json.dumps(sample()).encode()))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    stats = remote.HelperStats()
    stats.attach([{"id": device_id, "hostname": "box"}])
    previous = (await stats.poll())[device_id]
    assert previous["state"] == "live"
    # Keep the view open while the local daemon changes or loses the peer.
    for status in (
        {**status, "BackendState": "Stopped"},
        {"BackendState": "Running", "Self": {"ID": "unrelated", "TailscaleIPs": [host.strip("[]")]}},
        {"BackendState": "Running", "Self": {"ID": device_id, "TailscaleIPs": host.strip("[]")}},
        {"BackendState": "Running", "Self": {}, "Peer": None},
        None,
    ):
        stats.next_poll = 0
        result = await stats.poll()
        assert result[device_id] == {**previous, "state": "offline"}
        assert requests == [host.strip("[]")]


def test_lan_placeholder_never_contacts_unlisted_ip(client, paired, monkeypatch, tmp_path):
    import nodehq.services.tailscale as tailscale

    path = tmp_path / "devices.local.json"
    paired("http://100.64.10.12:8841")
    config = json.loads(path.read_text())
    config["lan_devices"] = [{"id": "linux-box", "lan_ip": "100.64.10.12"}]
    path.write_text(json.dumps(config))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: None)
    monkeypatch.setattr(tailscale, "read_status", lambda: None)
    send = AsyncMock(return_value=httpx.Response(401))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    assert client.get("/api/fleet").json()["devices"][0]["status"] == "not_joined"
    assert client.get("/api/fleet/helpers").json() == {"linux-box": {"state": "offline"}}
    send.assert_not_called()


@pytest.mark.anyio
async def test_queued_helper_gets_full_timeout(monkeypatch):
    keys = [f"box-{i}" for i in range(17)]
    config = _config(monkeypatch, keys)
    stats = remote.HelperStats()
    stats.attach([{"id": key, "hostname": key} for key in keys])
    pool = asyncio.Semaphore(16)
    peak = active = 0

    async def send(self, request):
        nonlocal peak, active
        active += 1
        peak = max(active, peak)
        try:
            async with pool:
                if request.headers["Authorization"] != "Bearer " + config[keys[-1]]["token"]:
                    await asyncio.Event().wait()
                await asyncio.sleep(0.01)
                return httpx.Response(200, headers={"Content-Type": "application/json"},
                                      stream=Body(json.dumps(sample()).encode()))
        finally:
            active -= 1

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.setattr(remote, "TIMEOUT", 0.1)
    samples = await stats.poll()
    assert samples[keys[-1]]["state"] == "live"
    assert peak == 16
    assert all(samples[key]["state"] == "offline" for key in keys[:-1])


def test_reflected_auth_never_logged(client, paired, caplog):
    import logging
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Reflector(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response_only(401)
            self.send_header("X-Reflection", self.headers["Authorization"])
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Reflector) as server:
        token = paired(f"http://127.0.0.1:{server.server_port}")
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            client.get("/api/fleet")
            with caplog.at_level(logging.DEBUG), caplog.at_level(logging.DEBUG, "httpcore.http11"):
                result = client.get("/api/fleet/helpers")
            assert result.json()["peer"] == {"state": "offline"}
            leaked = token in caplog.text or token in result.text
            assert not leaked
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_config_resolving_inside_share_cannot_pair(client, paired, monkeypatch, tmp_root, tmp_path):
    paired()
    config = tmp_path / "devices.local.json"
    target = config.rename(tmp_root / "inventory.json")
    config.symlink_to(target)
    send = AsyncMock()
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    assert "helper" not in client.get("/api/fleet").json()["devices"][1]
    assert client.get("/api/fleet/helpers").json() == {}
    send.assert_not_called()
