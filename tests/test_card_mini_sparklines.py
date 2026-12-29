"""The dashboard gets bounded, private card trends with its existing fleet request."""

from dataclasses import replace
import json
import math
import secrets
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import httpx
import pytest

from nodehq.helper import metrics
from nodehq.main import create_app
from nodehq.services import remote_helper, telemetry
from nodehq.services.metrics_history import MAX_SPARK_POINTS, MetricsHistory, Point, counter_point


def counters(rx, tx):
    return SimpleNamespace(bytes_recv=rx, bytes_sent=tx)


def network(monkeypatch, readings, times):
    read = Mock(side_effect=readings)
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(net_io_counters=read))
    monkeypatch.setattr(metrics, "time", SimpleNamespace(monotonic=Mock(side_effect=times)))
    return metrics.NetworkRates(), read


def test_monotonic_rates_first_sample_idle_wrap_and_recovery(monkeypatch):
    sample, read = network(monkeypatch, [
        counters(100, 400), counters(350, 401), counters(350, 401),
        counters(0, 501), counters(50, 0), counters(70, 80),
    ], [10, 12, 13, 15, 16, 16.5])
    assert sample() == (None, None)
    assert sample() == (125.0, 0.5)
    assert sample() == (0.0, 0.0)
    assert sample() == (None, 50.0)
    assert sample() == (50.0, None)
    assert sample() == (40.0, 160.0)
    read.assert_called_with(nowrap=False)


@pytest.mark.parametrize("invalid", [None, OSError(), counters(-1, 1), counters(math.nan, 1),
                                     counters(1, True), counters(1, 2**64)])
def test_counter_failure_clears_baseline(monkeypatch, invalid):
    sample, _ = network(monkeypatch, [counters(1, 1), invalid, counters(20, 30)], range(3))
    assert [sample() for _ in range(3)] == [(None, None)] * 3
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert sample() == (None, None)


@pytest.mark.parametrize("elapsed", [0, -1, math.nan, math.inf, 1e-320])
def test_invalid_intervals_and_overflow_do_not_produce_rates(monkeypatch, elapsed):
    sample, _ = network(monkeypatch, [counters(5, 6), counters(10, 11)], [0, elapsed])
    assert sample() == sample() == (None, None)


def payload(**fields):
    return {"version": 1, "timestamp": time.time(), "cpu_pct": 8, "gpu_pct": None,
            "ram": {"used": 5, "total": 20}, "disk": None,
            "reasons": {"gpu_pct": "unavailable", "disk": "unavailable"}, **fields}


@pytest.mark.parametrize("bad", [None, -0.01, True, math.nan, math.inf, -math.inf, 10**400, "private", {}])
def test_optional_rates_are_numeric_or_null_and_never_echo_metadata(bad):
    sample = payload(net_rx_bps=bad, net_tx_bps=0)
    accepted = remote_helper.validate(sample)
    assert accepted["net_rx_bps"] is None
    assert accepted["net_tx_bps"] == 0.0
    assert counter_point(sample).net_rx_bps is None
    assert counter_point(accepted).cpu_percent == 8
    with pytest.raises(ValueError):
        remote_helper.validate({**sample, "interface": "private"})


def test_host_and_helper_collect_only_rates_when_requested(monkeypatch):
    providers = metrics.Providers(lambda: 0, lambda: (1, 2), lambda: None, lambda: (1, 4))
    read = Mock(return_value=(125.5, None))
    monkeypatch.setattr(metrics, "_network", read)
    legacy = metrics.collect(providers, network=False)
    read.assert_not_called()
    assert not set(metrics.NETWORK_FIELDS).intersection(legacy)
    assert counter_point(remote_helper.validate(legacy)).net_tx_bps is None
    sample = metrics.collect(providers)
    read.assert_called_once_with()
    accepted = remote_helper.validate(sample)
    assert (accepted["net_rx_bps"], accepted["net_tx_bps"]) == (125.5, None)
    monkeypatch.setattr(metrics, "collect", lambda: sample)
    point = telemetry.collect_host_stats()
    assert (point.cpu_percent, point.memory_percent, point.net_rx_bps, point.net_tx_bps) == (0, 50, 125.5, None)


@pytest.mark.anyio
@pytest.mark.parametrize("extra", [{}, {"net_rx_bps": 42.5, "net_tx_bps": None}])
async def test_dashboard_requests_rates_but_accepts_old_helpers(extra):
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield json.dumps(payload(**extra)).encode()

    async def respond(request):
        assert request.headers["X-NodeHQ-Network"] == "1"
        assert request.url.path == "/metrics" and not request.url.query
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Body())

    pair = remote_helper.pairing({"url": "http://127.0.0.1:8841", "token": secrets.token_urlsafe(32)})
    async with httpx.MockTransport(respond) as transport:
        point = counter_point(await remote_helper.read_snapshot(transport, pair))
    assert point.net_rx_bps == extra.get("net_rx_bps")
    assert point.net_tx_bps is None and point.memory_percent == 25


def test_ring_keeps_network_only_samples_and_drops_invalid_values():
    history = MetricsHistory(max_points=2)
    history.record_host({"net_rx_bps": float("inf"), "net_tx_bps": -2})
    assert not history.read("host")["points"]
    history.record_host({"cpu_percent": 10})
    history.record_host({"net_rx_bps": 0, "net_tx_bps": 15})
    history.record_host({"net_rx_bps": 11.5, "net_tx_bps": None, "interface": "private"})
    history.set_host_id("local")
    data = history.read("local")
    assert [(p["net_rx_bps"], p["net_tx_bps"]) for p in data["points"]] == [(0, 15), (11.5, None)]
    assert data["summary"]["cpu"]["avg"] is None
    assert "private" not in json.dumps(data, allow_nan=False)


def test_cards_skip_stale_missing_offline_and_unpaired_samples():
    history = MetricsHistory()
    now = time.time()
    devices = [{"id": name, "status": "online", "helper": {"state": "live"}}
               for name in ("stale", "empty", "offline", "unpaired", "failed", "unknown")]
    devices[2]["status"] = "offline"
    del devices[3]["helper"]
    devices[4]["helper"]["state"] = "offline"
    for device in devices[:-1]:
        key = device["id"]
        if key != "empty":
            history.record(key, Point(now - (31 if key == "stale" else 0), 15, None, None, None))
    history.attach_sparklines(devices, 24, demo=False)
    assert all("sparklines" not in d for d in devices)


def test_demo_does_not_reuse_live_ring_even_for_matching_id():
    history = MetricsHistory()
    history.record("workstation", Point(time.time(), 99, None, None, None, 91234567, None))
    devices = [{"id": "workstation", "is_self": True}, {"id": "unknown"}]
    history.attach_sparklines(devices, 1, demo=False)
    live = devices[0]["sparklines"]
    assert live["net_rx_bps"] == [91234567]
    history.attach_sparklines(devices, 1, demo=True)
    assert devices[0]["sparklines"]["net_rx_bps"] == [1_200_000]
    assert "sparklines" not in devices[1]
    history.attach_sparklines(devices, 1, demo=False)
    assert devices[0]["sparklines"] == live


def test_fleet_batches_host_and_helper_without_repolling(client, monkeypatch, tmp_path):
    path = tmp_path / "devices.local.json"
    token = secrets.token_urlsafe(32)
    url = "http://127.0.0.1:8841"
    path.write_text(json.dumps({"helpers": {"peer": {"url": url, "token": token}}}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": {"ID": "local", "HostName": "sample"},
        "Peer": {"p": {"ID": "peer", "HostName": "sample-peer", "Online": True},
                 "q": {"ID": "other", "HostName": "other", "Online": True}},
    })
    now = time.time()
    host = Mock(side_effect=[Point(now - i, 20 + i, None, 75, 0, rx, None)
                             for i, rx in [(3, 9), (2, None), (1, 0)]])
    monkeypatch.setattr("nodehq.main.collect_host_stats", host)
    peer = AsyncMock(return_value=remote_helper.validate(payload(net_rx_bps=1_200_000, net_tx_bps=400)))
    monkeypatch.setattr(remote_helper, "read_snapshot", peer)
    assert all("sparklines" not in d for d in client.get("/api/fleet").json()["devices"])
    for _ in range(3):
        assert client.get("/api/telemetry/host").is_success
    assert client.get("/api/fleet/helpers").json()["peer"]["state"] == "live"
    response = client.get("/api/fleet?points=2")
    assert response.headers["cache-control"] == "no-store"
    assert token not in response.text and url not in response.text
    local, paired, other = response.json()["devices"]
    assert local["sparklines"] == {"ts": [now - 2, now - 1], "cpu_percent": [22, 21], "net_rx_bps": [None, 0]}
    assert "sparklines" not in other
    assert paired["sparklines"]["memory_percent"] == [25]
    assert paired["sparklines"]["net_rx_bps"] == [1_200_000]
    assert paired["sparklines"]["net_tx_bps"] == [400]
    assert client.get("/api/fleet/peer/history").json()["points"][0]["net_tx_bps"] == 400
    path.write_text("{}")
    assert "sparklines" not in client.get("/api/fleet").json()["devices"][1]
    assert host.call_count == 3
    peer.assert_awaited_once()


@pytest.mark.parametrize("points", ["", "invalid", "2.5", 0, -1, MAX_SPARK_POINTS + 1])
def test_fleet_rejects_invalid_point_counts(client, points):
    assert client.get("/api/fleet", params={"points": points, "demo": 1}).status_code == 422


@pytest.mark.parametrize("demo", [0, 1])
def test_batch_requires_auth_even_for_query_demo(settings, demo):
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        path = f"/api/fleet?points=24&demo={demo}"
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-API-Token": "wrong"}).status_code == 401
        assert client.get(path + "&token=wrong").status_code == 401


@pytest.mark.parametrize("mode", ["query", "server", "hosted"])
def test_demo_cards_are_repeatable_and_isolated(monkeypatch, settings, mode):
    def forbidden(*args, **kwargs):
        pytest.fail("A demo card reached a live adapter")

    for target in ("nodehq.services.fleet.read_status", "nodehq.services.remote_helper.read_devices",
                   "nodehq.services.remote_helper.read_snapshot", "nodehq.main.collect_host_stats",
                   "nodehq.helper.metrics.collect_network"):
        monkeypatch.setattr(target, forbidden)
    cfg = replace(settings, demo_mode=mode != "query", hosted_demo=mode == "hosted")
    headers = {} if cfg.hosted_demo else {"X-API-Token": cfg.api_token}
    with TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client:
        params = {"demo": int(mode == "query")}

        def batch(**extra):
            response = client.get("/api/fleet", params={**params, **extra})
            assert response.is_success and response.json()["mode"] == "demo"
            return {d["id"]: d["sparklines"] for d in response.json()["devices"] if "sparklines" in d}

        cards = batch()
        assert cards == batch()
        assert set(cards) == {"workstation", "windows-pc", "mini-pc", "iphone", "ipad"}
        assert cards["workstation"] != cards["windows-pc"]
        for series in cards.values():
            assert set(series) == {"ts", "cpu_percent", "memory_percent", "net_rx_bps", "net_tx_bps"}
            assert all(len(values) == 24 for values in series.values())
            for key, bound in (("cpu_percent", 8), ("memory_percent", 3),
                               ("net_rx_bps", 300_000), ("net_tx_bps", 100_000)):
                values = series[key]
                assert max(values) > min(values) > 0
                assert all(abs(a - b) < bound for a, b in zip(values, values[1:]))
        readings = client.get("/api/fleet/workstation/history", params=params).json()["points"]
        for count in (1, MAX_SPARK_POINTS):
            for key, values in batch(points=count)["workstation"].items():
                assert values == [p[key] for p in readings[-count:]]
        if mode == "query":
            assert client.get("/api/fleet/workstation/history").json()["points"] == []
