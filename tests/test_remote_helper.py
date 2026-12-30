"""Exercise the authenticated fleet boundary and the outbound helper contract."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import os
import secrets
import sys
from threading import Event, Thread
import time
from unittest.mock import ANY, AsyncMock, Mock

from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
import pytest

from helper_network import authorized, network, reply, sample
from nodehq.helper.__main__ import MetricsServer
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


def test_apply_restores_pair_generations_after_suspension():
    stats = remote.HelperStats()
    stats.names = {"peer": ("peer",), "new": ("new",)}
    stats._apply({"peer": None})
    previous = stats._pair_generations["peer"]
    series = stats.samples["peer"]["series"]
    stats._apply(None)
    assert stats.suspended and not stats._pair_generations

    entries = {"peer": None, "new": None}
    stats._apply(entries)
    assert not stats.suspended
    assert stats.samples["peer"]["series"] == series
    assert stats.samples["new"]["state"] == "pending"
    restored = stats._pair_generations.copy()
    assert restored.keys() == entries.keys()
    assert restored["peer"] is not previous
    stats._apply(entries)
    assert stats._pair_generations == restored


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
            assert "helper" not in host and peer["helper"] == {"state": "pending", "series": ANY}
            stats = client.get("/api/fleet/helpers")
            assert stats.json()["peer"]["state"] == "live"
            assert stats.json()["peer"]["disk"]["total"] > 0
            assert stats.json()["peer"]["smart_status"] in {"healthy", "warning", "failing", "unknown"}
            assert "gpu_temp_c" in stats.json()["peer"]
            cached = client.get("/api/fleet")
            current = cached.json()["devices"][1]["helper"]
            original = stats.json()["peer"]
            assert original["series"] == peer["helper"]["series"]
            assert 0 < current.pop("fresh_ms") <= original.pop("fresh_ms") <= 30000
            assert current == original
            for response in (fleet, stats, cached, client.get("/api/meta")):
                assert response.status_code == 200
                assert token not in response.text and url not in response.text
            assert token not in caplog.text
            paired(url)  # Rotate without reloading the fleet.
            rotated = client.get("/api/fleet/helpers").json()["peer"]
            assert rotated == {"state": "offline", "series": ANY}
            assert rotated["series"] != original["series"]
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
    monkeypatch.setattr(asyncio, "open_connection", send)
    paired(url)
    assert client.get("/api/fleet").status_code == 200
    assert client.get("/api/fleet/helpers").json() == {"peer": {"state": "offline", "series": ANY}}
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
    monkeypatch.setattr(asyncio, "open_connection", send)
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


class _ControlledDeadlines:
    """Drive one operation's deadlines while keeping real authorization and poll timeouts."""

    def __init__(self, operation=remote.HelperStats._request):
        self.operation = operation
        self.requests = []
        self.expired = 0

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def timeout(self, delay):
        caller = sys._getframe(1)
        if caller.f_code is self.operation.__code__:
            if self.operation is remote.HelperStats.attach:
                assert delay == remote.ATTACH_TIMEOUT == 0.25
            else:
                assert delay == remote.TIMEOUT and delay > 0
            # After forced cancellation, queued and recovery requests use the real budget.
            deadline = asyncio.timeout(delay if self.expired else None)
            self.requests.append(deadline)
            return deadline
        return asyncio.timeout(delay)

    def expire(self):
        self.expire_batch(self.requests[-1:])

    def expire_batch(self, deadlines):
        assert deadlines
        now = asyncio.get_running_loop().time()
        for deadline in deadlines:
            deadline.reschedule(now)
            self.expired += 1


@pytest.mark.parametrize("failure", [
    "stale", "future", "unauthorized", "timeout", "offline", "redirect", "media", "size", "length",
    "compression", "invalid-json", "leaked-field", "out-of-range", "bad-type", "bad-total", "nan",
    "reason", "version", "missing",
])
def test_preserve_previous_and_recover(client, paired, monkeypatch, failure):
    token = paired()
    calls = []
    bad = False

    async def send(host, request):
        calls.append(host)
        assert authorized(request, token)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        data = sample()
        if bad:
            if failure == "stale":
                data["timestamp"] -= 300
            elif failure == "future":
                data["timestamp"] += 300
            elif failure == "unauthorized":
                return reply(token.encode(), status=401)
            elif failure == "timeout":
                deadlines.expire()
                await asyncio.Event().wait()
            elif failure == "offline":
                raise ConnectionError("offline")
            elif failure == "redirect":
                return reply(b"", {"Location": "http://192.0.2.2"}, 302)
            elif failure == "media":
                headers["Content-Type"] = "text/html"
            elif failure == "size":
                return reply(json.dumps(data).encode() + b" " * 4096, headers)
            elif failure == "length":
                headers["Content-Length"] = "99999"
            elif failure == "compression":
                headers["Content-Encoding"] = "gzip"
            elif failure == "invalid-json":
                return reply(b"{", headers)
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
        return reply(json.dumps(data).encode(), headers)

    network(monkeypatch, send)
    # Exercise the production deadline setting without depending on runner speed.
    deadlines = _ControlledDeadlines()
    monkeypatch.setattr(remote, "asyncio", deadlines)
    # Expire the poll throttle without changing asyncio's monotonic clock.
    clock = type("Clock", (), {"monotonic": lambda: 3 * len(calls), "time": time.time})
    monkeypatch.setattr(remote, "time", clock)
    assert client.get("/api/fleet").status_code == 200 and not calls
    previous = client.get("/api/fleet/helpers").json()["peer"]
    assert previous["state"] == "live"
    assert 0 < previous.pop("fresh_ms") <= 30000
    bad = True
    clock.monotonic = lambda: 10
    response = client.get("/api/fleet/helpers")
    expected = "stale" if failure in ("stale", "future") else "offline"
    assert response.json()["peer"] == {**previous, "state": expected}
    assert token not in response.text and len(calls) == 2
    bad = False
    clock.monotonic = lambda: 20
    assert client.get("/api/fleet/helpers").json()["peer"]["state"] == "live"
    assert deadlines.expired == (1 if failure == "timeout" else 0)


def test_recovery_survives_delayed_connected_authorization(client, paired, monkeypatch):
    original_poll = remote.HelperStats.poll
    original_verify = remote.HelperStats._verify
    polls = 0
    delayed = 0

    async def poll(self):
        nonlocal polls
        polls += 1
        return await original_poll(self)

    async def verify(self, is_remote, connected):
        nonlocal delayed
        result = await original_verify(self, is_remote, connected)
        if polls == 3 and connected:
            # A scheduling delay longer than the test's former 50 ms deadline,
            # but still far below the production request deadline.
            delayed += 1
            await asyncio.sleep(0.08)
        return result

    monkeypatch.setattr(remote.HelperStats, "poll", poll)
    monkeypatch.setattr(remote.HelperStats, "_verify", verify)
    test_preserve_previous_and_recover(client, paired, monkeypatch, "length")
    assert delayed == 1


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
    monkeypatch.setattr(remote, "read_devices", lambda path: {"helpers": helpers})
    return helpers


@pytest.mark.parametrize(("key", "expected"), [
    ("node", ["node"]),  # The other device has this short hostname.
    ("shared", []),
    ("linked", ["other"]),
    ("NODE.EXAMPLE.TEST.", ["other"]),
    ("shared.a.test", ["a"]),
    ("shared.a.test.", ["a"]),
])
@pytest.mark.anyio
async def test_unique_pairing_and_dns_root(monkeypatch, key, expected):
    _config(monkeypatch, [key])
    devices = [
        {"id": "other", "hostname": "node.example.test", "lan_id": "linked"},
        {"id": "node", "hostname": "host.example.test"},
        {"id": "a", "hostname": "shared.a.test."},
        {"id": "b", "hostname": "shared.b.test"},
    ]
    stats = remote.HelperStats()
    await stats.attach(devices)
    assert [d["id"] for d in devices if "helper" in d] == expected


@pytest.mark.anyio
async def test_id_config_wins_and_duplicate_ids_fail_closed(monkeypatch):
    helpers = _config(monkeypatch, ["box", "id"])
    devices = [{"id": "id", "hostname": "box.example.test"}]
    stats = remote.HelperStats()
    await stats.attach(devices)
    assert stats.targets["id"] == remote.pairing(helpers["id"])
    await stats.attach([{"id": "id", "hostname": name} for name in ("box", "another")])
    assert not stats.targets


@pytest.mark.anyio
@pytest.mark.parametrize(("device_id", "host"), [
    ("local", "100.64.10.11"), ("peer", "100.64.10.12"), ("peer", "[fd7a:115c:a1e0::3]"),
])
async def test_only_current_device_addresses_receive_auth(monkeypatch, device_id, host):
    from nodehq.services import tailscale

    config = _config(monkeypatch, [device_id], host)
    status = network_status()
    status["Self"]["TailscaleIPs"].append("fd7a:115c:a1e0::2")
    status["Peer"]["p"]["TailscaleIPs"].append("fd7a:115c:a1e0:0::3")
    monkeypatch.setattr(tailscale, "read_status", lambda: status)
    requests = []

    async def send(host, request):
        requests.append(host)
        assert authorized(request, config[device_id]["token"])
        assert request.lower().split(b"\r\n").count(b"x-nodehq-hardware: 1") == 1
        return reply()

    network(monkeypatch, send)
    stats = remote.HelperStats()
    await stats.attach([{"id": device_id, "hostname": "box"}])
    previous = (await stats.poll())[device_id]
    assert previous["state"] == "live"
    assert 0 < previous.pop("fresh_ms") <= 30000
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
    send = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", send)
    assert client.get("/api/fleet").json()["devices"][0]["status"] == "not_joined"
    assert client.get("/api/fleet/helpers").json() == {"linux-box": {"state": "offline", "series": ANY}}
    send.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("queued", [1, 2])
async def test_queued_helper_gets_full_timeout(monkeypatch, queued):
    keys = [f"box-{i}" for i in range(16 + queued)]
    config = _config(monkeypatch, keys)
    stats = remote.HelperStats()
    await stats.attach([{"id": key, "hostname": key} for key in keys])
    deadlines = _ControlledDeadlines()
    monkeypatch.setattr(remote, "asyncio", deadlines)
    peak = active = 0

    async def send(host, request):
        nonlocal peak, active
        active += 1
        peak = max(active, peak)
        try:
            if any(authorized(request, config[key]["token"]) for key in keys[16:]):
                # No queued helper may start its deadline with the first batch.
                assert deadlines.expired == 16
                await asyncio.sleep(0.01)
                return reply()
            if active == 16:
                assert len(deadlines.requests) == 16
                deadlines.expire_batch(deadlines.requests)
            await asyncio.Event().wait()
        finally:
            active -= 1

    network(monkeypatch, send)
    samples = await stats.poll()
    assert peak == 16
    assert len(deadlines.requests) == len(keys)
    assert all(deadline.expired() for deadline in deadlines.requests[:16])
    assert all(deadline.when() is not None and not deadline.expired() for deadline in deadlines.requests[16:])
    assert all(samples[key]["state"] == "live" for key in keys[16:])
    assert all(samples[key]["state"] == "offline" for key in keys[:16])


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
            assert result.json()["peer"] == {"state": "offline", "series": ANY}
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
    monkeypatch.setattr(asyncio, "open_connection", send)
    assert "helper" not in client.get("/api/fleet").json()["devices"][1]
    assert client.get("/api/fleet/helpers").json() == {}
    send.assert_not_called()


def network_status(**overrides):
    return {"BackendState": "Running", "TUN": True,
            "Self": {"ID": "local", "InNetworkMap": True, "TailscaleIPs": ["100.64.10.11"]},
            "Peer": {"p": {"ID": "peer", "InNetworkMap": True, "HostName": "peer",
                           "TailscaleIPs": ["100.64.10.12"]}}, **overrides}


@pytest.mark.anyio
@pytest.mark.parametrize("late", ["outage", "removal"])
async def test_superseded_discovery_cannot_suspend_or_unpair(settings, monkeypatch, tmp_path, late):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://100.64.10.12:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    entered, release = Event(), Event()

    def discover():
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
            return None if late == "outage" else network_status(Peer={})
        return network_status()

    monkeypatch.setattr("nodehq.services.fleet.read_status", discover)
    monkeypatch.setattr(remote.tailscale, "read_status", network_status)
    writes = network(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=create_app(settings)), base_url="http://localhost",
                           headers={"X-API-Token": settings.api_token}) as client:
        older = asyncio.create_task(client.get("/api/fleet"))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            # Browser and alert monitor use the same serialized status read.
            # Queue the next discovery before releasing the older read.
            request = asyncio.create_task(client.get("/api/fleet"))
            await asyncio.sleep(0)
            release.set()
            newer = (await request).json()
            pending = newer["devices"][1]["helper"]
        finally:
            release.set()
        await older
        sample = (await client.get("/api/fleet/helpers")).json()["peer"]
        assert sample["state"] == "live" and sample["series"] == pending["series"]
        assert writes == ["100.64.10.12"]


@pytest.mark.anyio
async def test_discovery_superseded_during_config_read(monkeypatch):
    _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "box"}]
    network(monkeypatch)
    await stats.attach(devices)
    previous = (await stats.poll())["peer"]
    entered, release = asyncio.Event(), asyncio.Event()
    read = stats._read

    async def delayed(**kwargs):
        result = await read(**kwargs)
        entered.set()
        await release.wait()
        return result

    monkeypatch.setattr(stats, "_read", delayed)
    async with asyncio.timeout(1):
        older = asyncio.create_task(stats.attach([]))
        await entered.wait()
        newer = stats.begin_discovery()
        release.set()
        assert (await older)["helpers_pending"]
        assert stats.samples["peer"]["timestamp"] == previous["timestamp"]
        await stats.attach(devices, discovery=newer)
    assert devices[0]["helper"]["series"] == previous["series"]


def test_initial_outage_signals_only_configured_helpers(client, monkeypatch, tmp_path):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: None)
    assert not client.get("/api/fleet").json().get("discovery_pending")
    pair = {"url": "http://100.64.10.12:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    response = client.get("/api/fleet")
    assert response.json()["devices"] == [] and response.json()["discovery_pending"] is True
    assert all(value not in response.text for value in pair.values())
    monkeypatch.setattr("nodehq.services.fleet.read_status", network_status)
    recovered = client.get("/api/fleet").json()
    assert not recovered.get("discovery_pending")
    assert recovered["devices"][1]["helper"]["state"] == "pending"
    path.write_text(json.dumps({"lan_devices": [{"id": "box"}], "helpers": {
        "box": {**pair, "url": "http://127.0.0.1:8841"},
    }}))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: None)
    local = client.get("/api/fleet").json()
    assert "helper" in local["devices"][0] and not local.get("discovery_pending")


def test_poll_recovers_discovery_after_other_browser_closes(client, monkeypatch, tmp_path):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://100.64.10.12:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    clock = Mock(time=time.time, monotonic=Mock(return_value=100))
    monkeypatch.setattr(remote, "time", clock)
    discover = Mock(side_effect=[network_status(), None, None, network_status()])
    monkeypatch.setattr("nodehq.services.fleet.read_status", discover)
    verify = Mock(side_effect=network_status)
    monkeypatch.setattr(remote.tailscale, "read_status", verify)
    writes = network(monkeypatch)
    client.get("/api/fleet")
    original = client.get("/api/fleet/helpers").json()["peer"]
    assert original["state"] == "live"

    # A second tab sees an outage, then closes. Only the original tab polls.
    assert client.get("/api/fleet").json()["discovery_pending"]
    verify.reset_mock()
    for now in (100, 105, 105, 106):
        clock.monotonic.return_value = now
        assert client.get("/api/fleet/helpers").json()["peer"]["state"] == "offline"
    assert discover.call_count == 3 and writes == ["100.64.10.12"]
    verify.assert_not_called()
    clock.monotonic.return_value = 115
    recovered = client.get("/api/fleet/helpers").json()["peer"]
    assert recovered["state"] == "live" and recovered["series"] == original["series"]
    assert discover.call_count == 4 and verify.call_count == 3
    assert writes == ["100.64.10.12"] * 2


@pytest.mark.anyio
async def test_late_poll_discovery_cannot_restore_removed_peer(monkeypatch):
    _config(monkeypatch, ["peer"], "100.64.10.12")
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "peer"}])
    monkeypatch.setattr(remote, "REDISCOVERY_INTERVAL", 0)
    await stats.attach([], discovery_available=False)
    entered, release = Event(), Event()

    def stale():
        entered.set()
        assert release.wait(2)
        return network_status()

    monkeypatch.setattr("nodehq.services.fleet.read_status", stale)
    writes = network(monkeypatch)
    polling = asyncio.create_task(stats.poll())
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        await stats.attach([])
    finally:
        release.set()
    assert await polling == {} and not writes


@pytest.fixture
def inventory_deadlines(monkeypatch):
    # These two scenarios require confirmed inventory on specific requests.
    # Control only the display timer. Keep the real file, worker, generation
    # checks and independently bounded authorization and connection paths.
    deadlines = _ControlledDeadlines(remote.HelperStats.attach)
    monkeypatch.setattr(remote, "asyncio", deadlines)
    yield deadlines
    assert deadlines.requests and all(not timer.expired() for timer in deadlines.requests)


@pytest.mark.anyio
@pytest.mark.parametrize("available", [True, False])
async def test_display_timeout_recovers_on_same_inventory(settings, tmp_path, monkeypatch, available):
    """Exercise the real display deadline with the same loop across HTTP requests."""
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    device = "peer" if available else "box"
    host = "100.64.10.12" if available else "127.0.0.1"
    pair = {"url": f"http://{host}:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"lan_devices": [{"id": "box"}], "helpers": {device: pair}}))
    monkeypatch.setattr("nodehq.services.fleet.read_status", network_status if available else lambda: None)
    entered, release = asyncio.Event(), asyncio.Event()
    display = remote.HelperStats._display_read
    reads = []

    async def held(self, snapshot):
        reads.append(asyncio.current_task())
        entered.set()
        await release.wait()
        return await display(self, snapshot)

    monkeypatch.setattr(remote.HelperStats, "_display_read", held)
    app = create_app(settings)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost",
                           headers={"X-API-Token": settings.api_token}) as api:
        try:
            async with asyncio.timeout(3):
                pending = (await api.get("/api/fleet")).json()
            assert entered.is_set() and pending["helpers_pending"] and pending["helpers_unavailable"]
            assert all("helper" not in d for d in pending["devices"])
            assert len(reads) == 1 and not reads[0].done()
        finally:
            release.set()
        await asyncio.wait_for(asyncio.shield(reads[0]), 2)
        # Reusing the finished read starts a separate generation check. Its
        # worker can also outlast the display budget, even with a warm cache.
        recovery = _ControlledDeadlines(remote.HelperStats.attach)
        monkeypatch.setattr(remote, "asyncio", recovery)
        ready = (await api.get("/api/fleet")).json()
        assert len(recovery.requests) == 1 and not recovery.requests[0].expired()
        assert not ready.get("helpers_pending") and not ready.get("discovery_pending")
        assert next(d for d in ready["devices"] if d["id"] == device)["helper"]["state"] == "pending"
        assert len(reads) == 1


@pytest.mark.parametrize("available", [True, False])
def test_lan_inventory_retries_same_file_after_read_failure(client, monkeypatch, tmp_path, available, inventory_deadlines):
    from nodehq import devices

    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://127.0.0.1:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"lan_devices": [{"id": "box"}], "helpers": {"box": pair}}))
    monkeypatch.setattr("nodehq.services.fleet.read_status", network_status if available else lambda: None)
    read = Mock(side_effect=[TimeoutError(), devices.read_devices(path)])
    monkeypatch.setattr(devices, "read_devices", read)
    first = client.get("/api/fleet").json()
    assert all(d["id"] != "box" for d in first["devices"])
    assert first.get("helpers_pending") or first.get("discovery_pending")
    for _ in range(2):
        recovered = client.get("/api/fleet").json()
        assert not recovered.get("discovery_pending") and not recovered.get("helpers_pending")
        box = next(d for d in recovered["devices"] if d["id"] == "box")
        assert box["helper"]["state"] == "pending"
    assert read.call_count == 2
    assert len(inventory_deadlines.requests) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("key", ["linked", "box", "box.example.test"])
async def test_fallback_and_retained_device_share_one_pairing(monkeypatch, key):
    _config(monkeypatch, [key])
    writes = network(monkeypatch)
    stats = remote.HelperStats()
    stable = {"id": "peer", "hostname": "box.example.test", "lan_id": "linked"}
    placeholder = {"id": "linked", "hostname": "box.example.test"}
    await stats.attach([stable])
    series = (await stats.poll())["peer"]["series"]
    for _ in range(2):
        await stats.attach([placeholder], discovery_available=False)
        stats.next_poll = 0
        samples = await stats.poll()
        assert list(samples) == ["peer"] and samples["peer"]["series"] == series
        assert "helper" not in placeholder
    assert writes == ["127.0.0.1"] * 3
    await stats.attach([stable])
    assert stable["helper"]["series"] == series


def test_discovery_outage_preserves_only_unchanged_pairings(client, monkeypatch, tmp_path, inventory_deadlines):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://100.64.10.12:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    status = network_status()
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status)
    monkeypatch.setattr(remote.tailscale, "read_status", network_status)
    writes = network(monkeypatch)
    initial = client.get("/api/fleet").json()
    assert not initial.get("helpers_pending")
    assert next(d for d in initial["devices"] if d["id"] == "peer")["helper"]["state"] == "pending"
    previous = client.get("/api/fleet/helpers").json()["peer"]
    assert previous["state"] == "live"
    previous.pop("fresh_ms")

    status = None
    outage = client.get("/api/fleet").json()
    assert outage["devices"] == [] and outage["tailnet"] == "unavailable"
    connect = AsyncMock(side_effect=ConnectionError)
    monkeypatch.setattr(asyncio, "open_connection", connect)
    offline = {**previous, "state": "offline"}
    assert outage["discovery_pending"] and outage["retained_helpers"] == {"peer": offline}
    assert client.get("/api/fleet/helpers").json() == {"peer": offline}
    connect.assert_not_called()
    assert writes == ["100.64.10.12"]
    status = network_status()
    status["Peer"]["p"]["Online"] = False
    assert client.get("/api/fleet").json()["devices"][1]["helper"] == offline
    assert client.get("/api/fleet/helpers").json()["peer"] == offline
    connect.assert_awaited_once()

    status = None
    pair["token"] = secrets.token_urlsafe(32)
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    replaced = client.get("/api/fleet").json()["retained_helpers"]["peer"]
    assert "cpu_pct" not in replaced and replaced["series"] != previous["series"]
    rotated = client.get("/api/fleet/helpers").json()["peer"]
    assert "cpu_pct" not in rotated and rotated["series"] != previous["series"]
    path.write_text("{}")
    removed = client.get("/api/fleet").json()
    assert not removed.get("discovery_pending") and not removed.get("retained_helpers")
    assert client.get("/api/fleet/helpers").json() == {}
    connect.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("during", ["connect", "response"])
async def test_discovery_loss_during_poll(monkeypatch, during):
    _config(monkeypatch, ["peer"], "100.64.10.12")
    monkeypatch.setattr(remote.tailscale, "read_status", network_status)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "peer"}])
    network(monkeypatch)
    previous = (await stats.poll())["peer"]
    previous.pop("fresh_ms")

    async def lose_discovery():
        await stats.attach([], discovery_available=False)

    async def respond(host, data):
        await lose_discovery()
        return reply(json.dumps({**sample(), "cpu_pct": 90}).encode())

    writes = network(monkeypatch, respond, connected=lose_discovery if during == "connect" else None)
    stats.next_poll = 0
    assert (await stats.poll())["peer"] == {**previous, "state": "offline"}
    assert writes == ([] if during == "connect" else ["100.64.10.12"])
    # A complete inventory without the device is authoritative.
    await stats.attach([])
    assert await stats.poll() == {}


@pytest.mark.anyio
@pytest.mark.parametrize("case", [
    "userspace", "missing-tun", "non-bool", "missing-id", "dns-only", "other-id", "case-change",
    "duplicate-ip", "anonymous-claim", "self-conflict", "duplicate-id",
    "expired", "past-expiry", "invalid-expiry", "missing-map", "removed", "hostname-pair",
])
async def test_reject_unverified_remote_identity(monkeypatch, case):
    status = network_status()
    peer = status["Peer"]["p"]
    if case == "userspace":
        status["TUN"] = False
    elif case == "missing-tun":
        del status["TUN"]
    elif case == "non-bool":
        status["TUN"] = 1
    elif case in ("missing-id", "dns-only"):
        del peer["ID"]
        if case == "dns-only":
            del peer["HostName"]
            peer["DNSName"] = "peer.example.test."
    elif case in ("other-id", "case-change"):
        peer["ID"] = "other" if case == "other-id" else "Peer"
    elif case in ("duplicate-ip", "anonymous-claim", "duplicate-id"):
        status["Peer"]["q"] = {**peer, "ID": {"duplicate-ip": "other", "anonymous-claim": "",
                                               "duplicate-id": "peer"}[case]}
    elif case == "self-conflict":
        status["Self"]["TailscaleIPs"] = peer["TailscaleIPs"]
    elif case == "expired":
        peer["Expired"] = True
    elif case in ("past-expiry", "invalid-expiry"):
        peer["KeyExpiry"] = "2000-01-01T00:00:00Z" if case == "past-expiry" else "invalid"
    elif case == "removed":
        peer["InNetworkMap"] = False
    elif case == "missing-map":
        del peer["InNetworkMap"]
    _config(monkeypatch, ["box" if case == "hostname-pair" else "peer"], "100.64.10.12")
    monkeypatch.setattr(remote.tailscale, "read_status", lambda: status)
    send = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", send)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    await stats.poll()
    send.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("rotate", [False, True])
@pytest.mark.parametrize("when", ["lookup", "queue"])
async def test_pair_change_prevents_dispatch(monkeypatch, rotate, when):
    keys = ["first", "peer"] if when == "queue" else ["peer"]
    config = _config(monkeypatch, keys, "100.64.10.12")
    if when == "queue":
        config["first"]["url"] = "http://127.0.0.1:8841"
    monkeypatch.setattr(remote, "CONCURRENCY", 1)
    sent = []
    changed = False

    def change():
        nonlocal changed
        changed = True
        if rotate:
            config["peer"]["token"] = secrets.token_urlsafe(32)
        else:
            del config["peer"]

    def lookup():
        if when == "lookup" and not changed:
            change()
        return network_status()

    async def send(host, request):
        sent.append(host)
        if host == "127.0.0.1":
            change()
        return reply(b"", status=401)

    monkeypatch.setattr(remote.tailscale, "read_status", lookup)
    network(monkeypatch, send)
    stats = remote.HelperStats()
    await stats.attach([{"id": key, "hostname": key} for key in keys])
    result = await stats.poll()
    assert sent == (["127.0.0.1"] if when == "queue" else [])
    assert result.get("peer") == ({"state": "pending", "series": ANY} if rotate else None)


@pytest.mark.anyio
async def test_mixed_fleet_deadline_and_single_flight(monkeypatch):
    keys = [f"box-{i}" for i in range(97)]
    config = _config(monkeypatch, keys)
    stats = remote.HelperStats()
    await stats.attach([{"id": key, "hostname": key} for key in keys])
    cached = {**stats.samples[keys[-1]], "state": "live", **sample()}
    stats.samples[keys[-1]] = cached
    release = asyncio.Event()
    calls = 0

    async def send(host, request):
        nonlocal calls
        calls += 1
        if not authorized(request, config[keys[0]]["token"]):
            await release.wait()
        return reply()

    network(monkeypatch, send)
    monkeypatch.setattr(remote, "POLL_DEADLINE", 0.15, raising=False)
    assert remote.TIMEOUT * ((len(keys) - 1) // remote.CONCURRENCY) >= 9
    try:
        async with asyncio.timeout(1):
            results = await asyncio.gather(stats.poll(), stats.poll())
        for result in results:
            assert result[keys[0]]["state"] == "live"
            assert result[keys[1]]["state"] == "pending"
            assert 0 < result[keys[-1]].pop("fresh_ms") <= 30000
            assert result[keys[-1]] == cached
        assert calls <= remote.CONCURRENCY + 1
    finally:
        release.set()
    async with asyncio.timeout(2):
        while stats.samples[keys[-1]] is cached:
            await asyncio.sleep(0.01)
    assert all(value["state"] == "live" for value in (await stats.poll()).values())
    assert calls == len(keys)


def test_config_checks_off_event_loop(client, monkeypatch, paired):
    paired()
    original = remote.HelperStats._config
    checks = []

    def checked(self):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            checks.append("worker")
        else:
            checks.append("event loop")
        return original(self)

    monkeypatch.setattr(remote.HelperStats, "_config", checked)
    network(monkeypatch)
    assert client.get("/api/fleet").status_code == 200
    assert client.get("/api/fleet/helpers").status_code == 200
    assert len(checks) >= 2 and set(checks) == {"worker"}


@pytest.mark.anyio
async def test_same_size_rotation_during_lookup(monkeypatch, tmp_path):

    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))

    def rotate():
        helpers = {"peer": {"url": "http://100.64.10.12", "token": secrets.token_urlsafe(32)}}
        path.write_text(json.dumps({"helpers": helpers}))

    rotate()
    original = path.stat()

    def lookup():
        rotate()
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        return network_status()

    monkeypatch.setattr(remote.tailscale, "read_status", lookup)
    send = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", send)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    assert (await stats.poll()) == {"peer": {"state": "pending", "series": ANY}}
    send.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("stall", [1, 2, 3], ids=["inventory", "before-connect", "before-write"])
async def test_poll_recovers_while_old_config_read_is_still_blocked(monkeypatch, stall):
    config = _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "box"}]
    await stats.attach(devices)
    previous = devices[0]["helper"]["series"]
    original = stats._config
    entered, release, finished = Event(), Event(), Event()
    calls = 0

    def read():
        nonlocal calls
        calls += 1
        result = original()
        if calls == stall:
            entered.set()
            release.wait(3)
            finished.set()
        return result

    async def respond(host, request):
        assert authorized(request, config["peer"]["token"])
        return reply()

    writes = network(monkeypatch, respond)
    monkeypatch.setattr(stats, "_config", read)
    monkeypatch.setattr(remote, "AUTH_TIMEOUT", 0.06)
    monkeypatch.setattr(remote, "POLL_DEADLINE", 0.2)
    try:
        await stats.poll()
        assert entered.is_set() and not writes
        config["peer"]["token"] = secrets.token_urlsafe(32)
        current = (await stats.poll())["peer"]
        assert current["state"] == "live" and current["series"] != previous
        assert not finished.is_set()
        release.set()
        assert await asyncio.to_thread(finished.wait, 1)
        assert (await stats.poll())["peer"]["series"] == current["series"]
        assert writes == ["127.0.0.1"]
    finally:
        release.set()
        await stats.close()


@pytest.mark.anyio
async def test_slow_config_counts_toward_deadline_and_shutdown(monkeypatch):
    stats = remote.HelperStats()
    _config(monkeypatch, ["peer"])
    await stats.attach([{"id": "peer", "hostname": "box"}])
    started, release = Event(), Event()

    def blocked():
        started.set()
        release.wait(3)
        return {}

    monkeypatch.setattr(stats, "_config", blocked)
    monkeypatch.setattr(remote, "POLL_DEADLINE", 0.1)
    try:
        async with asyncio.timeout(1):
            assert await stats.poll() == {"peer": {"state": "pending", "series": ANY}}
            assert started.is_set()
            await stats.close()
            assert stats._batch.done()
    finally:
        release.set()


@pytest.mark.anyio
async def test_exact_stable_id_with_lowercase_card(monkeypatch):
    status = network_status()
    status["Peer"]["p"].update(ID="TestPeer", KeyExpiry="2100-01-01T00:00:00Z")
    monkeypatch.setattr(remote.tailscale, "read_status", lambda: status)
    _config(monkeypatch, ["TestPeer"], "100.64.10.12")
    writes = network(monkeypatch)
    stats = remote.HelperStats()
    await stats.attach([{"id": "testpeer", "hostname": "box"}])
    assert (await stats.poll())["testpeer"]["state"] == "live"
    assert writes == ["100.64.10.12"]


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["symlink", "key-expiry"])
async def test_change_while_resolving_share(monkeypatch, tmp_path, tmp_root, change):
    from datetime import datetime, timezone
    from pathlib import Path
    import nodehq.helper as helper

    target = tmp_path / "first.json"
    target.write_text(json.dumps({"helpers": {"peer": {
        "url": "http://100.64.10.12", "token": secrets.token_urlsafe(32)}}}))
    replacement = tmp_path / "replacement.json"
    replacement.write_text("{}")
    path = tmp_path / "devices.local.json"
    path.symlink_to(target)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    status = network_status()
    status["Peer"]["p"]["KeyExpiry"] = "2030-01-01T00:00:00Z"
    looked_up = False
    changed = False

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2031 if changed else 2029, 1, 1, tzinfo=timezone.utc)

    def lookup():
        nonlocal looked_up
        looked_up = True
        return status

    original = Path.resolve

    def resolve(self, *args, **kwargs):
        nonlocal changed
        if self == tmp_root and looked_up and not changed:
            changed = True
            if change == "symlink":
                link = tmp_path / "next-link"
                link.symlink_to(replacement)
                link.replace(path)
        return original(self, *args, **kwargs)

    if change == "key-expiry":
        monkeypatch.setattr(helper, "datetime", Clock)
    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(remote.tailscale, "read_status", lookup)
    send = AsyncMock()
    monkeypatch.setattr(asyncio, "open_connection", send)
    stats = remote.HelperStats(tmp_root)
    await stats.attach([{"id": "peer", "hostname": "box"}])
    result = await stats.poll()
    assert changed
    send.assert_not_called()
    assert result == ({} if change == "symlink" else {"peer": {"state": "offline", "series": ANY}})


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["stopped", "userspace", "reassigned", "local-change"])
async def test_tunnel_change_during_final_config_read(monkeypatch, change):
    _config(monkeypatch, ["peer"], "100.64.10.12")
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    before = network_status()
    after = network_status()
    if change == "stopped":
        after["BackendState"] = "Stopped"
    elif change == "userspace":
        after["TUN"] = False
    elif change == "reassigned":
        after["Peer"]["p"]["ID"] = "replacement"
    else:
        after["Self"]["ID"] = "replacement"
    config = stats._config
    looked_up = changed = False

    def lookup():
        nonlocal looked_up
        looked_up = True
        return after if changed else before

    def revalidate():
        nonlocal changed
        if looked_up:
            changed = True
        return config()

    monkeypatch.setattr(stats, "_config", revalidate)
    monkeypatch.setattr(remote.tailscale, "read_status", lookup)
    connect = AsyncMock()
    writes = network(monkeypatch, connected=connect)
    result = await stats.poll()
    assert changed and result["peer"]["state"] == "offline"
    connect.assert_not_called()
    assert not writes


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["rotation", "timeout"])
@pytest.mark.parametrize("check", [2, 3], ids=["before-connect", "after-connect"])
async def test_final_status_is_bounded_and_checks_config_generation(monkeypatch, tmp_path, change, check):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    path.write_text(json.dumps({"helpers": {"peer": {
        "url": "http://100.64.10.12", "token": secrets.token_urlsafe(32)}}}))
    calls = 0

    def lookup():
        nonlocal calls
        calls += 1
        if calls == check:
            if change == "rotation":
                path.write_text("{}")
            else:
                time.sleep(0.4)
        return network_status()

    monkeypatch.setattr(remote, "AUTH_TIMEOUT", 0.08, raising=False)
    monkeypatch.setattr(remote.tailscale, "read_status", lookup)
    connect = AsyncMock()
    writes = network(monkeypatch, connected=connect)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    async with asyncio.timeout(0.3):
        result = await stats.poll()
    assert calls == check and result.get("peer", {}).get("state") != "live"
    assert connect.call_count == (0 if check == 2 else 1)
    assert not writes


@pytest.mark.anyio
@pytest.mark.parametrize("fields", [
    {}, {"Expired": True}, {"InNetworkMap": False}, {"KeyExpiry": "2000-01-01T00:00:00Z"},
    {"TailscaleIPs": []}, {"TailscaleIPs": ["100.64.10.11", "bad"]}, {"TailscaleIPs": ["192.0.2.1"]}, {"TailscaleIPs": ["127.0.0.1"]},
])
async def test_remote_poll_requires_current_self(monkeypatch, fields):
    status = network_status()
    status["Self"] = {**status["Self"], **fields} if fields else {}
    _config(monkeypatch, ["peer"], "100.64.10.12")
    monkeypatch.setattr(remote.tailscale, "read_status", lambda: status)
    writes = network(monkeypatch)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    assert (await stats.poll())["peer"]["state"] == "offline"
    assert not writes


@pytest.mark.anyio
async def test_fleet_without_helpers_skips_share(monkeypatch, tmp_path, tmp_root):
    from pathlib import Path

    path = tmp_path / "devices.local.json"
    path.write_text(Path("devices.local.example.json").read_text())
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    resolve = Path.resolve

    def check(self, *args, **kwargs):
        assert self != tmp_root
        return resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", check)
    stats = remote.HelperStats(tmp_root)
    devices = [{"id": "peer", "hostname": "box"}]
    await stats.attach(devices)
    assert "helper" not in devices[0] and await stats.poll() == {}


@pytest.mark.anyio
async def test_stalled_attachment_returns_plain_fleet(monkeypatch):
    stats = remote.HelperStats()
    entered, release = Event(), Event()
    calls = 0

    def stalled():
        nonlocal calls
        calls += 1
        entered.set()
        release.wait(2)
        return {"peer": None}

    monkeypatch.setattr(remote, "ATTACH_TIMEOUT", 0.05, raising=False)
    monkeypatch.setattr(stats, "_config", stalled)
    devices = [{"id": "peer", "hostname": "box"}]
    try:
        async with asyncio.timeout(0.5):
            await stats.attach(devices)
            await stats.attach(devices)
        assert entered.is_set() and calls == 1
    finally:
        release.set()
        await stats.close()
    assert "helper" not in devices[0]


@pytest.mark.anyio
@pytest.mark.parametrize("changed", [False, True])
async def test_slow_attachment_consumes_only_current_generation(monkeypatch, tmp_path, changed):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://127.0.0.1:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "box"}]
    load = stats._config
    calls = 0

    def slow():
        nonlocal calls
        calls += 1
        time.sleep(0.3)
        return load()

    monkeypatch.setattr(stats, "_config", slow)
    try:
        await stats.attach(devices)
        assert "helper" not in devices[0]
        await asyncio.wait_for(asyncio.shield(stats._reading), 1)
        if changed:
            path.write_text("{}")
        await stats.attach(devices)
        if changed:
            assert "helper" not in devices[0] and not stats.targets
            return
        assert devices[0]["helper"]["state"] == "pending" and calls == 1
        writes = network(monkeypatch)
        assert (await stats.poll())["peer"]["state"] == "live"
        assert writes == ["127.0.0.1"] and calls >= 3
    finally:
        await stats.close()


@pytest.mark.anyio
async def test_attachment_retains_slow_metadata_validation(monkeypatch):
    config = _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "box"}]
    metadata = Mock(wraps=remote._generation)
    monkeypatch.setattr(remote, "_generation", metadata)
    config_call = stats.config_call
    resume = asyncio.Event()

    async def held(fn, *args, **kwargs):
        # Expire the display request while its read or validation is in flight.
        # Keep the independent authorization deadline and real worker calls.
        if fn == stats._load or fn is metadata:
            deadlines.expire()
            await resume.wait()
        return await config_call(fn, *args, **kwargs)

    try:
        async with asyncio.timeout(3):
            with monkeypatch.context() as stalled:
                stalled.setattr(stats, "config_call", held)
                for step in ("_reading", "_validation"):
                    deadlines = _ControlledDeadlines(remote.HelperStats.attach)
                    stalled.setattr(remote, "asyncio", deadlines)
                    resume.clear()
                    assert (await stats.attach(devices))["helpers_pending"]
                    assert "helper" not in devices[0] and deadlines.expired == 1
                    task = getattr(stats, step)
                    assert task is not None and not task.done()
                    if step == "_reading":
                        resume.set()
                        await asyncio.shield(task)

                # Resume only after the retry starts waiting on the same validation.
                # A completed validation would require a fresh inventory observation.
                deadlines = _ControlledDeadlines(remote.HelperStats.attach)
                stalled.setattr(remote, "asyncio", deadlines)
                asyncio.get_running_loop().call_soon(resume.set)
                result = await stats.attach(devices)
                assert not result.get("helpers_pending") and deadlines.expired == 0
                assert devices[0]["helper"]["state"] == "pending"
                assert metadata.call_count == 3
        # The display check is never sufficient to authorize a connection.
        config.clear()
        connect = AsyncMock(side_effect=ConnectionError)
        monkeypatch.setattr(asyncio, "open_connection", connect)
        assert await stats.poll() == {}
        connect.assert_not_called()
    finally:
        await stats.close()


@pytest.mark.anyio
@pytest.mark.parametrize("adding", [True, False])
async def test_completed_validation_must_match_current_inventory(settings, monkeypatch, tmp_path, adding):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr(remote.fleet, "read_status", network_status)
    pair = {"url": "http://127.0.0.1:8841", "token": secrets.token_urlsafe(32)}
    paired = json.dumps({"helpers": {"peer": pair}})
    path.write_text("{}" if adding else paired)
    stats = remote.HelperStats()
    monkeypatch.setattr("nodehq.main.HelperStats", lambda *args, **kwargs: stats)
    generation = remote._generation

    def slow():
        time.sleep(0.06)
        return generation()

    try:
        async with AsyncClient(transport=ASGITransport(app=create_app(settings)), base_url="http://localhost",
                               headers={"X-API-Token": settings.api_token}) as client:
            with monkeypatch.context() as stalled:
                stalled.setattr(remote, "ATTACH_TIMEOUT", 0.02)
                stalled.setattr(remote, "_generation", slow)
                # Both deferred steps finish between requests, before the file changes.
                for step in ("_reading", "_validation"):
                    assert (await client.get("/api/fleet")).json()["helpers_pending"]
                    await asyncio.wait_for(asyncio.shield(getattr(stats, step)), 1)
                path.write_text(paired if adding else "{}")
                # The inventory already observed the file. Another slow stat
                # during attachment would time out on every retry.
                stalled.setattr(remote, "_generation", Mock(side_effect=AssertionError("redundant stat")))
                pending = (await client.get("/api/fleet")).json()
            assert pending.get("helpers_pending") and "helper" not in pending["devices"][1]
            assert not stats.targets
            response = await client.get("/api/fleet")
            assert str(path) not in response.text and pair["token"] not in response.text
            current = response.json()
            assert not current.get("helpers_pending")
            assert ("helper" in current["devices"][1]) == adding
            assert set(stats.targets) == ({"peer"} if adding else set())
    finally:
        await stats.close()


@pytest.mark.anyio
async def test_completed_validation_cannot_reverse_poll_removal(monkeypatch, tmp_path):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://127.0.0.1:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pair}}))
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "box"}]
    await stats.attach(devices)
    generation = remote._generation

    def slow():
        time.sleep(0.06)
        return generation()

    with monkeypatch.context() as stalled:
        stalled.setattr(remote, "ATTACH_TIMEOUT", 0.02)
        stalled.setattr(remote, "_generation", slow)
        assert (await stats.attach(devices))["helpers_pending"]
        await asyncio.wait_for(asyncio.shield(stats._reading), 1)
        assert (await stats.attach(devices))["helpers_pending"]
        await asyncio.wait_for(asyncio.shield(stats._validation), 1)
    path.write_text("{}")
    assert await stats.poll() == {}
    await stats.attach(devices)
    assert "helper" not in devices[0] and not stats.targets


@pytest.mark.anyio
async def test_series_order_survives_replacement_during_outage(monkeypatch):
    config = _config(monkeypatch, ["peer"], "100.64.10.12")
    stats = remote.HelperStats()
    monkeypatch.setattr(remote.tailscale, "read_status", network_status)
    network(monkeypatch)
    await stats.attach([{"id": "peer", "hostname": "box"}])
    original = (await stats.poll())["peer"]
    epoch, sequence = original["series"].split(":")
    for _ in range(12):
        config["peer"]["token"] = secrets.token_urlsafe(32)
        outage = await stats.attach([], discovery_available=False)
        replacement = outage["retained_helpers"]["peer"]
        assert "cpu_pct" not in replacement and "timestamp" not in replacement
        current, number = replacement["series"].split(":")
        assert current == epoch and int(number) > int(sequence)
        sequence = number


@pytest.mark.anyio
async def test_completed_background_read_cannot_authorize_dispatch(monkeypatch):
    config = _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "box"}]
    await stats.attach(devices)
    connect = AsyncMock(side_effect=ConnectionError)
    monkeypatch.setattr(asyncio, "open_connection", connect)
    with monkeypatch.context() as stalled:
        stalled.setattr(remote, "ATTACH_TIMEOUT", 0.02)
        load = stats._config

        def slow():
            time.sleep(0.05)
            return load()

        stalled.setattr(stats, "_config", slow)
        await stats.attach(devices)
        await asyncio.wait_for(asyncio.shield(stats._reading), 1)
    # Keep the same file metadata. Dispatch still requires an independent read.
    config.clear()
    assert await stats.poll() == {}
    connect.assert_not_called()


@pytest.mark.anyio
async def test_observation_order_resets_on_repair(monkeypatch):
    config = _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    now = time.time()

    async def poll(cpu, age):
        async def send(host, request):
            return reply(json.dumps({**sample(), "cpu_pct": cpu, "timestamp": now - age}).encode())

        network(monkeypatch, send)
        stats.next_poll = 0
        return (await stats.poll())["peer"]

    original = await poll(12, 8)
    current = await poll(65, 1)
    delayed = await poll(12, 8)
    assert delayed["cpu_pct"] == current["cpu_pct"] == 65
    assert original["series"] == current["series"] == delayed["series"]
    config["peer"]["token"] = secrets.token_urlsafe(32)
    replacement = await poll(9, 10)
    assert replacement["cpu_pct"] == 9 and replacement["series"] != current["series"]


@pytest.mark.anyio
async def test_series_starts_before_first_success(monkeypatch):
    config = _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "peer"}]
    await stats.attach(devices)
    pending = devices[0]["helper"]
    assert pending["state"] == "pending" and pending["series"]
    monkeypatch.setattr(asyncio, "open_connection", AsyncMock(side_effect=ConnectionError))
    offline = (await stats.poll())["peer"]
    assert offline == {**pending, "state": "offline"}
    network(monkeypatch)
    stats.next_poll = 0
    live = (await stats.poll())["peer"]
    assert live["state"] == "live" and live["series"] == pending["series"]
    config["peer"]["token"] = secrets.token_urlsafe(32)
    await stats.attach(devices)
    replacement = devices[0]["helper"]
    assert replacement["state"] == "pending" and replacement["series"] != live["series"]
    assert "timestamp" not in replacement


@pytest.mark.anyio
async def test_current_sample_resets_series_after_clock_rollback(monkeypatch):
    _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "peer"}])
    clock = Mock(monotonic=time.monotonic)
    monkeypatch.setattr(remote, "time", clock)

    async def poll(now, timestamp):
        clock.time.return_value = now

        async def send(host, request):
            return reply(json.dumps({**sample(), "timestamp": timestamp}).encode())

        network(monkeypatch, send)
        stats.next_poll = 0
        return (await stats.poll())["peer"]

    original = await poll(4600, 4600)
    stale = await poll(1000, 900)
    assert stale["state"] == "stale" and stale["series"] == original["series"]
    current = await poll(1000, 1000)
    assert current["state"] == "live" and current["timestamp"] == 1000
    assert current["series"] != original["series"]
    following = await poll(1001, 1001)
    assert following["timestamp"] == 1001 and following["series"] == current["series"]
    assert (await poll(1002, 999))["timestamp"] == 1001


def test_fleet_flags_inconclusive_config_until_confirmed(client, paired, monkeypatch, tmp_path):
    paired()
    network(monkeypatch)
    client.get("/api/fleet")
    previous = client.get("/api/fleet/helpers").json()["peer"]
    with monkeypatch.context() as stalled:
        stalled.setattr(remote.HelperStats, "_read", AsyncMock(side_effect=TimeoutError))
        fleet = client.get("/api/fleet").json()
        assert fleet["helpers_pending"] is True
        assert "helper" not in fleet["devices"][1]
    recovered = client.get("/api/fleet").json()
    assert not recovered.get("helpers_pending")
    assert recovered["devices"][1]["helper"]["timestamp"] == previous["timestamp"]
    (tmp_path / "devices.local.json").write_text("{}")
    removed = client.get("/api/fleet").json()
    assert not removed.get("helpers_pending") and "helper" not in removed["devices"][1]
    assert client.get("/api/fleet/helpers").json() == {}


@pytest.mark.anyio
async def test_config_read_timeout_neither_unpairs_nor_authorizes(monkeypatch, paired):
    paired()
    stats = remote.HelperStats()
    devices = [{"id": "peer", "hostname": "linux-box"}]
    network(monkeypatch)
    await stats.attach(devices)
    previous = (await stats.poll())["peer"]
    assert previous["state"] == "live"
    connect = AsyncMock(side_effect=ConnectionError)
    monkeypatch.setattr(asyncio, "open_connection", connect)
    with monkeypatch.context() as stalled:
        stalled.setattr("nodehq.devices.json.load", Mock(side_effect=TimeoutError))
        await stats.attach(devices)
        assert "helper" not in devices[0]
        stats.next_poll = 0
        await stats.poll()
        connect.assert_not_called()
    await stats.attach(devices)
    assert devices[0]["helper"]["timestamp"] == previous["timestamp"]


@pytest.mark.anyio
async def test_attachment_timeout_preserves_paired_readings(monkeypatch):
    config = _config(monkeypatch, ["peer", "other"])
    stats = remote.HelperStats()
    devices = [{"id": key, "hostname": key} for key in config]
    network(monkeypatch)
    await stats.attach(devices)
    previous = await stats.poll()
    assert all(sample["state"] == "live" for sample in previous.values())
    with monkeypatch.context() as stalled:
        stalled.setattr(stats, "_read", AsyncMock(side_effect=TimeoutError))
        await stats.attach(devices)
    assert all("helper" not in device for device in devices)
    assert set(stats.targets) == set(previous)

    await stats.attach(devices)
    monkeypatch.setattr(asyncio, "open_connection", AsyncMock(side_effect=ConnectionError))
    stats.next_poll = 0
    failed = await stats.poll()
    for key, sample in previous.items():
        sample.pop("fresh_ms")
        assert failed[key] == {**sample, "state": "offline"}

    del config["other"]
    config["peer"]["token"] = secrets.token_urlsafe(32)
    await stats.attach(devices)
    assert devices[0]["helper"] == {"state": "pending", "series": ANY}
    assert devices[0]["helper"]["series"] != previous["peer"]["series"]
    assert "helper" not in devices[1] and stats.samples == {"peer": devices[0]["helper"]}


def test_server_freshness_counts_down_without_mutating_cache(monkeypatch):
    stats = remote.HelperStats()
    stats.samples["peer"] = {"timestamp": 100, "state": "live"}
    for now, expected in [(110, 20000), (129.5, 500), (131, 0)]:
        monkeypatch.setattr(remote.time, "time", lambda: now)
        reading = stats.snapshot("peer")
        assert reading.get("fresh_ms", 0) == expected
        assert reading["state"] == ("live" if expected else "stale")
    assert stats.samples["peer"] == {"timestamp": 100, "state": "live"}


@pytest.mark.anyio
@pytest.mark.parametrize("check", [2, 3], ids=["before-connect", "after-connect"])
async def test_slow_final_metadata_check_discards_ownership(monkeypatch, check):
    from types import SimpleNamespace

    _config(monkeypatch, ["peer"], "100.64.10.12")
    clock = SimpleNamespace(monotonic=lambda: 10.0, time=time.time)
    calls = 0

    def lookup():
        nonlocal calls
        calls += 1
        return network_status()

    generation = remote._generation

    def metadata():
        if calls == check:
            clock.monotonic = lambda: 11.0
        return generation()

    monkeypatch.setattr(remote, "time", clock)
    monkeypatch.setattr(remote, "_generation", metadata)
    monkeypatch.setattr(remote.tailscale, "read_status", lookup)
    connect = AsyncMock()
    writes = network(monkeypatch, connected=connect)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    assert (await stats.poll())["peer"]["state"] == "offline"
    assert calls == check
    assert connect.call_count == (0 if check == 2 else 1)
    assert not writes


@pytest.mark.anyio
async def test_attachment_skips_non_file_config(monkeypatch, tmp_path, tmp_root):
    from unittest.mock import Mock

    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path))
    read = Mock(return_value={})
    monkeypatch.setattr(remote, "read_devices", read)
    stats = remote.HelperStats(tmp_root)
    await stats.attach([{"id": "peer", "hostname": "box"}])
    read.assert_not_called()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX named pipes")
def test_fleet_ignores_fifo_config(client, paired, tmp_path, monkeypatch):
    from threading import Timer

    path = tmp_path / "devices.fifo"
    os.mkfifo(path)
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    # Release a regressed blocking reader so the test cannot hang the suite.
    unblocked = []

    def rescue():
        with os.fdopen(os.open(path, os.O_RDWR | os.O_NONBLOCK), "wb"):
            unblocked.append(True)

    guard = Timer(1, rescue)
    guard.start()
    try:
        response = client.get("/api/fleet")
        assert response.status_code == 200 and response.json()["devices"]
        assert not unblocked
        assert all("helper" not in d for d in response.json()["devices"])
    finally:
        guard.cancel()
        guard.join()


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["unpaired", "rotation", "replacement", "tunnel", "owner", "self", "unchanged"])
async def test_recheck_after_delayed_connect(tmp_path, monkeypatch, change):
    path = tmp_path / "devices.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pairing = {"url": "http://100.64.10.12:8841", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"peer": pairing}}))
    status = network_status()
    monkeypatch.setattr(remote.tailscale, "read_status", lambda: status)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    connected = False

    async def delayed():
        nonlocal connected, status
        await asyncio.sleep(0.08)
        connected = True
        status = network_status()
        if change == "unpaired":
            path.write_text("{}")
        elif change == "rotation":
            pairing["token"] = secrets.token_urlsafe(32)
            path.write_text(json.dumps({"helpers": {"peer": pairing}}))
        elif change == "replacement":
            # Even an identical pairing on a new inode invalidates this attempt.
            new = tmp_path / "new.json"
            new.write_bytes(path.read_bytes())
            new.replace(path)
        elif change == "tunnel":
            status["TUN"] = False
        elif change == "owner":
            status["Peer"]["p"]["ID"] = "different"
        elif change == "self":
            status["Self"]["ID"] = "different"

    writes = network(monkeypatch, connected=delayed)
    result = await stats.poll()
    assert connected
    assert writes == (["100.64.10.12"] if change == "unchanged" else [])
    assert (result.get("peer", {}).get("state") == "live") == (change == "unchanged")


@pytest.mark.anyio
@pytest.mark.parametrize(("source", "peer"), [
    (("192.0.2.5", 49152), None), (("100.64.10.13", 49152), None),
    (None, ("100.64.10.13", 8841)), (None, ("100.64.10.12", 8842)),
    ((), None), (None, ()),
])
async def test_connected_route_must_match_self_and_peer(monkeypatch, source, peer):
    _config(monkeypatch, ["peer"], "100.64.10.12")
    monkeypatch.setattr(remote.tailscale, "read_status", network_status)
    writes = network(monkeypatch, source=source, peer=peer)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    assert (await stats.poll())["peer"]["state"] == "offline"
    assert not writes


@pytest.mark.anyio
@pytest.mark.parametrize("padding", [0, 4096])
async def test_chunked_response_size_limit(monkeypatch, padding):
    async def send(host, request):
        body = json.dumps(sample()).encode() + b" " * padding
        chunks = b"".join(b"%x\r\n" % len(chunk) + chunk + b"\r\n" for chunk in (body[:10], body[10:]))
        return reply(chunks + b"0\r\n\r\n", {"Transfer-Encoding": "chunked"})

    _config(monkeypatch, ["peer"])
    network(monkeypatch, send)
    stats = remote.HelperStats()
    await stats.attach([{"id": "peer", "hostname": "box"}])
    assert (await stats.poll())["peer"]["state"] == ("offline" if padding else "live")


@pytest.mark.anyio
async def test_repeated_config_stalls_do_not_block_other_dashboard_work(monkeypatch):
    import asyncio
    from threading import Event

    _config(monkeypatch, ["peer"])
    stats = remote.HelperStats()
    release = Event()
    original = stats._load

    def stalled(*args, **kwargs):
        release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(stats, "_load", stalled)
    monkeypatch.setattr(remote, "AUTH_TIMEOUT", 0.05)
    loop = asyncio.get_running_loop()
    try:
        for _ in range(6):
            assert await stats._refresh() is None
        # Unrelated work uses the default executor and must still finish.
        assert await asyncio.wait_for(loop.run_in_executor(None, lambda: "ok"), 1) == "ok"
        assert len([job for job in stats._config_jobs if not job.done()]) <= remote.CONFIG_WORKERS
    finally:
        release.set()
        await stats.close()


@pytest.mark.anyio
async def test_cancelled_config_calls_keep_slots_until_threads_finish() -> None:
    import asyncio
    from threading import Event

    stats = remote.HelperStats()
    release = Event()
    entered = [Event() for _ in range(remote.CONFIG_WORKERS)]

    def stalled(index: int) -> int:
        entered[index].set()
        release.wait(5)
        return index

    try:
        for index in range(remote.CONFIG_WORKERS):
            task = asyncio.create_task(stats.config_call(stalled, index))
            for _ in range(100):
                if entered[index].is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered[index].is_set()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        for _ in range(4):
            with pytest.raises(TimeoutError, match="configuration reader busy"):
                await asyncio.wait_for(stats.config_call(lambda: 99), 0.5)
        assert stats._config_pool._work_queue.empty()
        release.set()
        result = None
        for _ in range(100):
            try:
                result = await stats.config_call(lambda: 7)
                break
            except TimeoutError:
                await asyncio.sleep(0.01)
        assert result == 7
    finally:
        release.set()
        await stats.close()


def test_updates_reject_inconclusive_inventory(client, paired, monkeypatch, tmp_path):
    paired()
    network(monkeypatch)
    url = "/api/fleet/peer/updates"
    previous = client.get(url).json()["helper"]
    assert previous["state"] == "live"
    path = tmp_path / "devices.local.json"
    original = path.read_bytes()
    path.write_text("{")
    response = client.get(url)
    assert response.status_code == 503 and response.headers["retry-after"] == "5"
    path.write_bytes(original)
    assert client.get(url).json()["helper"]["series"] == previous["series"]
    with monkeypatch.context() as outage:
        outage.setattr("nodehq.services.fleet.read_status", lambda: None)
        assert client.get(url).status_code == 503
    path.write_text("{}")
    assert client.get(url).json()["helper"] is None
