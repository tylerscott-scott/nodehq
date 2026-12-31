"""The dashboard gets bounded, private card trends with its existing fleet request."""

import asyncio
from dataclasses import replace
import json
import math
from pathlib import Path
import secrets
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi.testclient import TestClient
import pytest

from nodehq.helper import metrics
from nodehq.main import create_app
from nodehq.services import metrics_history, remote_helper, telemetry
from nodehq.services.metrics_history import (
    HOST_INTERVAL, MAX_POINTS, MAX_SPARK_POINTS, MetricsHistory, Point, counter_point,
)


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
    monkeypatch.setattr(metrics, "collect", lambda **kwargs: sample)
    point = telemetry.collect_host_stats()
    assert (point.cpu_percent, point.memory_percent, point.net_rx_bps, point.net_tx_bps) == (0, 50, 125.5, None)


@pytest.mark.anyio
@pytest.mark.parametrize("extra", [{}, {"net_rx_bps": 42.5, "net_tx_bps": None}])
async def test_dashboard_requests_rates_but_accepts_old_helpers(monkeypatch, tmp_path, extra):
    path = tmp_path / "devices.local.json"
    token = secrets.token_urlsafe(32)
    path.write_text(json.dumps({"helpers": {"peer": {"url": "http://127.0.0.1:8841", "token": token}}}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    captured = []

    async def connect(host, port, **kwargs):
        assert host == "127.0.0.1" and port == 8841
        reader = asyncio.StreamReader()
        writer = Mock()
        writer.write.side_effect = captured.append

        async def drain():
            raw = writer.write.call_args.args[0]
            lines = raw.split(b"\r\n")
            assert lines[0] == b"GET /metrics HTTP/1.1"
            assert b"X-NodeHQ-Network: 1" in lines
            assert f"Authorization: Bearer {token}".encode() in lines
            body = json.dumps(payload(**extra)).encode()
            reader.feed_data(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n" + body)
            reader.feed_eof()

        writer.drain = drain
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    history = MetricsHistory()
    stats = remote_helper.HelperStats(history=history)
    await stats.attach([{"id": "peer", "hostname": "box"}])
    result = await stats.poll()
    assert len(captured) == 1
    assert result["peer"]["state"] == "live"
    points = history.read("peer")["points"]
    assert len(points) == 1
    assert points[0]["net_rx_bps"] == extra.get("net_rx_bps")
    assert points[0]["net_tx_bps"] is None and points[0]["memory_percent"] == 25


def test_ring_keeps_network_only_samples_and_drops_invalid_values(monkeypatch):
    history = MetricsHistory(max_points=2)
    times = iter([100.0, 105.0, 110.0, 115.0])
    monkeypatch.setattr(metrics_history, "time", SimpleNamespace(time=lambda: next(times)))
    history.record_host({"net_rx_bps": float("inf"), "net_tx_bps": -2})
    assert not history.read("host", now=115.0)["points"]
    history.record_host({"cpu_percent": 10})
    history.record_host({"net_rx_bps": 0, "net_tx_bps": 15})
    history.record_host({"net_rx_bps": 11.5, "net_tx_bps": None, "interface": "private"})
    history.set_host_id("local")
    data = history.read("local", now=115.0)
    assert [(p["net_rx_bps"], p["net_tx_bps"]) for p in data["points"]] == [(0, 15), (11.5, None)]
    assert data["summary"]["cpu"]["avg"] is None
    assert "private" not in json.dumps(data, allow_nan=False)


def test_host_buckets_preserve_six_hours_with_network_fields():
    history = MetricsHistory()
    history.set_host_id("box")
    end = 200_000.0
    start = end - MAX_POINTS * HOST_INTERVAL
    for step in range(MAX_POINTS):
        base = start + step * HOST_INTERVAL
        history.record(None, Point(base + 1, 20, 40, None, None, 100.0 + step, 50.0))
        history.record(None, Point(base + 3, None, None, 60, None, 200.0 + step, None))
        # A late partial reading in the same bucket must not overwrite newer rates.
        history.record(None, Point(base + 2, 10, None, None, None, 1.0, 75.0))
    points = history.read("box", "6h", now=end)["points"]
    assert len(points) == MAX_POINTS == 4320
    assert points[0] == Point(start + 3, 10, 40, 60, None, 200.0, 75.0)._asdict()
    assert points[-1]["net_rx_bps"] == 200.0 + MAX_POINTS - 1
    assert points[-1]["net_tx_bps"] == 75.0


def test_entirely_unavailable_sample_suppresses_sparkline():
    history = MetricsHistory()
    history.set_host_id("local")
    now = time.time()
    host = {"id": "local", "is_self": True, "status": "online"}
    peer = {"id": "peer", "status": "online", "helper": {"state": "live"}}
    for device, key in ((host, None), (peer, "peer")):
        history.record(key, Point(now - 10, 30, 50, None, None, 1000, 200))
        history.attach_sparklines([device], 24, demo=False)
        assert device["sparklines"]["cpu_percent"] == [30]
        # An entirely unavailable sample must suppress the preceding reading.
        history.record(key, Point(now - 5, None, None, None, None, None, None))
        history.attach_sparklines([device], 24, demo=False)
        assert "sparklines" not in device
        # An older late valid sample cannot clear a newer unavailable measurement.
        history.record(key, Point(now - 8, 32, 51, None, None, 1100, 210))
        history.attach_sparklines([device], 24, demo=False)
        assert "sparklines" not in device
        # A newer valid reading restores the sparkline.
        history.record(key, Point(now - 1, 35, 52, None, None, 1200, 220))
        history.attach_sparklines([device], 24, demo=False)
        assert device["sparklines"]["cpu_percent"][-1] == 35


def test_initial_unavailable_measurement_suppresses_older_valid_sparkline():
    history = MetricsHistory()
    history.set_host_id("local")
    now = time.time()
    host = {"id": "local", "is_self": True, "status": "online"}
    peer = {"id": "peer", "status": "online", "helper": {"state": "live"}}
    for device, key in ((host, None), (peer, "peer")):
        # An unavailable measurement arriving before any valid point must be retained.
        history.record(key, Point(now - 5, None, None, None, None, None, None))
        history.record(key, Point(now - 10, 30, 50, None, None, 1000, 200))
        history.attach_sparklines([device], 24, demo=False)
        assert "sparklines" not in device
        assert "sparklines_fresh_ms" not in device
        # A newer valid reading restores the sparkline.
        history.record(key, Point(now - 1, 35, 52, None, None, 1200, 220))
        history.attach_sparklines([device], 24, demo=False)
        assert device["sparklines"]["cpu_percent"][-1] == 35
        assert 0 < device["sparklines_fresh_ms"] <= 30000


def test_host_sparklines_include_server_remaining_freshness(monkeypatch):
    history = MetricsHistory()
    history.set_host_id("local")
    now = 10_000.0
    monkeypatch.setattr(metrics_history, "time", SimpleNamespace(time=lambda: now))
    history.record(None, Point(now - 12.0, 28, 44, None, None, None, None))
    host = {"id": "local", "is_self": True, "status": "online"}
    history.attach_sparklines([host], 24, demo=False)
    assert host["sparklines"]["cpu_percent"] == [28]
    assert host["sparklines_fresh_ms"] == 18000
    # Once 30 seconds elapse, both sparklines and remaining freshness are omitted.
    now = 10_018.0
    history.attach_sparklines([host], 24, demo=False)
    assert "sparklines" not in host and "sparklines_fresh_ms" not in host
    # Demo sparklines remain static and omit live freshness metadata.
    demo_host = {"id": "workstation", "is_self": True, "status": "online"}
    history.attach_sparklines([demo_host], 24, demo=True)
    assert "sparklines" in demo_host and "sparklines_fresh_ms" not in demo_host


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


@pytest.mark.usefixtures("inventory_deadlines")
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
    base = (int(time.time()) // HOST_INTERVAL) * HOST_INTERVAL - 15
    ts1, ts2, ts3 = base + 1, base + 6, base + 11
    host = Mock(side_effect=[
        Point(ts1, 23, None, 75, 0, 9, None),
        Point(ts2, 22, None, 75, 0, None, None),
        Point(ts3, 21, None, 75, 0, 0, None),
    ])
    monkeypatch.setattr("nodehq.main.collect_host_stats", host)
    peer = AsyncMock(return_value=remote_helper.validate(payload(net_rx_bps=1_200_000, net_tx_bps=400)))
    monkeypatch.setattr(remote_helper.HelperStats, "_request", peer)
    assert all("sparklines" not in d for d in client.get("/api/fleet").json()["devices"])
    for _ in range(3):
        assert client.get("/api/telemetry/host").is_success
    assert client.get("/api/fleet/helpers").json()["peer"]["state"] == "live"
    response = client.get("/api/fleet?points=2")
    assert response.headers["cache-control"] == "no-store"
    assert token not in response.text and url not in response.text
    local, paired, other = response.json()["devices"]
    assert local["sparklines"] == {"ts": [ts2, ts3], "cpu_percent": [22, 21], "net_rx_bps": [None, 0]}
    assert 0 < local["sparklines_fresh_ms"] <= 30000
    assert "sparklines" not in other and "sparklines_fresh_ms" not in other
    assert paired["sparklines"]["memory_percent"] == [25]
    assert paired["sparklines"]["net_rx_bps"] == [1_200_000]
    assert paired["sparklines"]["net_tx_bps"] == [400]
    assert 0 < paired["sparklines_fresh_ms"] <= 30000
    assert client.get("/api/fleet/peer/history").json()["points"][0]["net_tx_bps"] == 400
    path.write_text("{}")
    assert "sparklines" not in client.get("/api/fleet").json()["devices"][1]
    assert host.call_count == 3
    peer.assert_awaited_once()


@pytest.mark.usefixtures("inventory_deadlines")
def test_future_helper_timestamp_is_server_normalized_and_recovers_after_clock_fix(client, monkeypatch, tmp_path):
    path = tmp_path / "devices.local.json"
    token = secrets.token_urlsafe(32)
    path.write_text(json.dumps({"helpers": {"peer": {"url": "http://127.0.0.1:8841", "token": token}}}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": {"ID": "local", "HostName": "sample"},
        "Peer": {"p": {"ID": "peer", "HostName": "sample-peer", "Online": True}},
    })
    clock = SimpleNamespace(wall=10_000.0, mono=100.0)
    fake_time = SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.mono)
    monkeypatch.setattr(remote_helper, "time", fake_time)
    monkeypatch.setattr("nodehq.services.metrics_history.time", fake_time)
    samples = iter([
        remote_helper.validate(payload(timestamp=10_010.0, cpu_pct=15)),
        remote_helper.validate(payload(timestamp=10_010.0, cpu_pct=15)),
        remote_helper.validate(payload(timestamp=10_006.0, cpu_pct=42)),
    ])
    monkeypatch.setattr(remote_helper.HelperStats, "_request", AsyncMock(side_effect=lambda *a: next(samples)))

    assert client.get("/api/fleet").is_success
    first = client.get("/api/fleet/helpers").json()["peer"]
    assert first["state"] == "live" and first["timestamp"] == 10_000.0
    fleet_first = client.get("/api/fleet").json()["devices"][1]
    assert fleet_first["helper"]["timestamp"] == 10_000.0
    assert fleet_first["sparklines"]["ts"] == [10_000.0]

    # Repeating the same future-skewed helper sample does not duplicate history.
    clock.wall, clock.mono = 10_003.0, 103.0
    repeat = client.get("/api/fleet/helpers").json()["peer"]
    assert repeat["timestamp"] == 10_000.0
    assert client.get("/api/fleet").json()["devices"][1]["sparklines"]["ts"] == [10_000.0]

    # Once the helper clock is corrected back to real time, fresh readings are accepted.
    clock.wall, clock.mono = 10_006.0, 106.0
    fixed = client.get("/api/fleet/helpers").json()["peer"]
    assert fixed["timestamp"] == 10_006.0 and fixed["cpu_pct"] == 42
    fleet_fixed = client.get("/api/fleet").json()["devices"][1]
    assert fleet_fixed["helper"]["timestamp"] == 10_006.0
    assert fleet_fixed["sparklines"]["ts"] == [10_000.0, 10_006.0]
    assert fleet_fixed["sparklines"]["cpu_percent"] == [15, 42]


@pytest.mark.usefixtures("inventory_deadlines")
def test_pairing_replacement_rotates_series_and_clears_sparklines(client, monkeypatch, tmp_path):
    path = tmp_path / "devices.local.json"
    token_a = secrets.token_urlsafe(32)
    token_b = secrets.token_urlsafe(32)
    url = "http://127.0.0.1:8841"
    path.write_text(json.dumps({"helpers": {"peer": {"url": url, "token": token_a}}}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": {"ID": "local", "HostName": "sample"},
        "Peer": {"p": {"ID": "peer", "HostName": "sample-peer", "Online": True}},
    })
    now = time.time()
    samples = iter([
        remote_helper.validate(payload(timestamp=now - 2, cpu_pct=19)),
        remote_helper.validate(payload(timestamp=now - 1, cpu_pct=77)),
    ])
    monkeypatch.setattr(remote_helper.HelperStats, "_request", AsyncMock(side_effect=lambda *a: next(samples)))

    assert client.get("/api/fleet").is_success
    first = client.get("/api/fleet/helpers").json()["peer"]
    series_a = first["series"]
    assert series_a and token_a not in series_a and url not in series_a
    assert client.get("/api/fleet").json()["devices"][1]["sparklines"]["cpu_percent"] == [19]

    path.write_text(json.dumps({"helpers": {"peer": {"url": url, "token": token_b}}}))
    before_poll = client.get("/api/fleet").json()["devices"][1]
    assert before_poll["helper"]["state"] == "pending"
    series_b = before_poll["helper"]["series"]
    assert series_b and series_b != series_a and token_b not in series_b and url not in series_b
    assert "sparklines" not in before_poll
    second = client.get("/api/fleet/helpers").json()["peer"]
    assert second["series"] == series_b
    after_poll = client.get("/api/fleet").json()["devices"][1]
    assert after_poll["sparklines"]["cpu_percent"] == [77]


@pytest.mark.usefixtures("inventory_deadlines")
def test_invalid_host_identity_and_suspension_omit_sparklines(client, monkeypatch, tmp_path):
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "absent.json"))
    status = {"Self": {"ID": "local", "HostName": "sample"}}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status)
    now = time.time()
    monkeypatch.setattr("nodehq.main.collect_host_stats", Mock(return_value=Point(now - 1, 30, 45, 50, None)))
    assert client.get("/api/fleet").is_success
    assert client.get("/api/telemetry/host").is_success
    assert client.get("/api/fleet").json()["devices"][0]["sparklines"]["cpu_percent"] == [30]

    # Losing the stable ID detaches host history and omits sparklines.
    status = {"Self": {"HostName": "sample"}}
    fallback = client.get("/api/fleet").json()["devices"][0]
    assert fallback["history_available"] is False
    assert "sparklines" not in fallback

    # Suspended history also hides sparklines during a fleet outage.
    history = MetricsHistory()
    history.set_host_id("local")
    history.record(None, Point(now - 1, 30, 45, 50, None))
    history.suspend()
    device = {"id": "local", "is_self": True, "status": "online"}
    history.attach_sparklines([device], 24, demo=False)
    assert "sparklines" not in device


def test_reduced_transparency_covers_sparkline_cards():
    css = Path("nodehq/static/card-sparklines.css").read_text(encoding="utf-8")
    media = "@media (prefers-reduced-transparency: reduce), (prefers-contrast: more)"
    assert media in css
    block = css.split(media, 1)[1]
    assert "body .hw-card:has(.card-sparklines:not(:empty))" in block
    assert "background: var(--sheet-bg);" in block
    assert "-webkit-backdrop-filter: none;" in block
    assert "backdrop-filter: none;" in block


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
                   "nodehq.services.remote_helper.HelperStats._request", "nodehq.main.collect_host_stats",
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
        assert set(cards) == {"workstation", "windows-pc", "mini-pc", "ipad"}  # Offline phone has no live data.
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


def test_pending_host_keeps_last_observation():
    history = MetricsHistory()
    history.set_host_id("local")
    host = {"id": "local", "is_self": True, "status": "online"}
    history.record_host({"observed_at": time.time() - 2, "cpu_load_pct": 23})
    history.record_host({"source": "live", "pending": True})
    history.attach_sparklines([host], 24, demo=False)
    assert host["sparklines"]["cpu_percent"] == [23]
    history.record_host({"observed_at": time.time()})
    history.attach_sparklines([host], 24, demo=False)
    assert "sparklines" not in host
