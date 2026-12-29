"""History is private, bounded, and independent of live adapters in demo mode."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import secrets
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from nodehq.main import create_app
from nodehq.services import metrics_history, remote_helper, telemetry
from nodehq.services.metrics_history import MAX_DEVICES, MAX_POINTS, MetricsHistory, Point

NOW = 50_000


def point(ts, cpu=10):
    return Point(ts, cpu, 50, 75, None)


def test_ring_evicts_oldest_points_and_least_recently_sampled_device():
    history = MetricsHistory(max_points=2, max_devices=2)
    history.record("a", point(NOW - 3))
    history.record("b", point(NOW - 2))
    history.record("a", point(NOW - 1))
    history.record("a", point(NOW))
    current = history.read("a", now=NOW)["points"]
    assert [p["ts"] for p in current] == [NOW - 1, NOW]
    current[-1]["cpu_percent"] = 99
    assert not history.read("unknown", now=NOW)["points"]
    assert history.read("b", now=NOW)["points"]
    history.record("c", point(NOW))
    assert not history.read("b", now=NOW)["points"]
    assert history.read("a", now=NOW)["points"][-1]["cpu_percent"] == 10
    assert history.read("c", now=NOW)["points"]
    assert not MetricsHistory().read("a", now=NOW)["points"]


@pytest.mark.parametrize("host", [False, True])
def test_late_samples_evict_by_timestamp(host):
    history = MetricsHistory(max_points=2)
    if host:
        history.set_host_id("box")
    for ts in (100, 110, 90):
        history.record(None if host else "box", point(ts))
    assert [p["ts"] for p in history.read("box", now=110)["points"]] == [100, 110]


def test_six_hours_of_overlapping_host_polls(monkeypatch):
    history = MetricsHistory()
    history.set_host_id("box")
    start = NOW - 21600
    monkeypatch.setattr(metrics_history, "time", SimpleNamespace(time=lambda: ts))
    for tick in range(0, 21600 * 2, 5):  # Local AI polls every 2.5 seconds.
        ts = start + tick / 2
        history.record_host({"cpu_load_pct": 42, "unified_mem_pct": 33})
    for ts in range(start, NOW, 10):
        history.record(None, Point(ts, 12, None, 60, 0))
    points = history.read("box", "6h", now=NOW)["points"]
    assert len(points) == MAX_POINTS == 4320
    assert points[0] == Point(start + 2.5, 42, 33, 60, 0)._asdict()
    assert points[-1]["ts"] == NOW - 2.5
    assert sum(p["disk_percent"] is not None for p in points) == 2160


def test_host_bucket_keeps_latest_available_value_per_metric():
    history = MetricsHistory()
    history.record(None, Point(101, 10, 12, None, None))
    history.set_host_id("box")
    history.record(None, Point(104, 0, None, None, 25))
    history.record(None, Point(103, 11, 14, 22, None))
    history.record(None, Point(105, 13, None, None, None))
    assert history.read("box", now=105)["points"] == [
        Point(104, 0, 14, 22, 25)._asdict(), Point(105, 13, None, None, None)._asdict(),
    ]


@pytest.mark.parametrize("limits", [
    {"max_points": 0}, {"max_devices": -1},
    {"max_points": MAX_POINTS + 1}, {"max_devices": MAX_DEVICES + 1},
])
def test_limits_cannot_disable_bounds(limits):
    with pytest.raises(ValueError):
        MetricsHistory(**limits)


def test_concurrent_readers_and_writers():
    history = MetricsHistory(max_points=32)

    def write(i):
        history.record("dev", point(NOW - i, i))
        snapshot = history.read("dev", now=NOW)["points"]
        assert len(snapshot) <= 32
        assert all(p["cpu_percent"] + p["ts"] == NOW for p in snapshot)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, range(100)))
    assert len(history.read("dev", now=NOW)["points"]) == 32


def test_self_pairing_removal_and_host_identity_changes():
    history = MetricsHistory()
    history.record(None, point(NOW))
    history.set_host_id("self-1")
    history.record("self-1", point(NOW - 5))
    assert len(history.read("self-1", now=NOW)["points"]) == 2
    history.forget("self-1")
    assert not history.read("self-1", now=NOW)["points"]
    history.record(None, point(NOW))
    history.set_host_id("self-2")
    assert not history.read("self-1", now=NOW)["points"]
    assert not history.read("self-2", now=NOW)["points"]


@pytest.mark.parametrize("replacement", [None, "", "bad..id", "bad id", "a" * 129])
def test_invalid_host_identity_clears_association(replacement):
    history = MetricsHistory()
    history.set_host_id("old")
    history.record(None, point(NOW - 10))
    history.set_host_id(replacement)
    history.record(None, point(NOW - 5))
    history.set_host_id("new")
    history.record(None, point(NOW))
    assert history.read("old", now=NOW)["points"] == []
    assert history.read("new", now=NOW)["points"] == [point(NOW)._asdict()]


@pytest.mark.parametrize("replacement", [{}, {"Self": {"ID": "bad..id"}}, {"Self": {"HostName": "old"}}])
def test_fleet_identity_loss_detaches_live_host(client, monkeypatch, tmp_path, replacement):
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "absent.json"))
    status = {"Self": {"ID": "old", "HostName": "old"}}
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: status)
    monkeypatch.setattr(telemetry.metrics, "collect", counters)
    assert client.get("/api/fleet").is_success
    assert client.get("/api/telemetry/host").is_success
    assert client.get("/api/fleet/old/history").json()["points"]
    status = replacement
    devices = client.get("/api/fleet").json()["devices"]
    assert all(not d["history_available"] for d in devices)
    assert client.get("/api/telemetry/host").is_success
    assert client.get("/api/fleet/old/history").json()["points"] == []


def test_paired_hostname_cannot_substitute_for_missing_host_id(client, tmp_path, monkeypatch):
    path = tmp_path / "devices.local.json"
    pair = {"url": "http://127.0.0.1", "token": secrets.token_urlsafe(32)}
    path.write_text(json.dumps({"helpers": {"box": pair}}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {"Self": {"HostName": "box"}})
    monkeypatch.setattr(remote_helper.HelperStats, "_request", AsyncMock(return_value=counters()))
    assert not client.get("/api/fleet").json()["devices"][0]["history_available"]
    assert client.get("/api/fleet/helpers").json()["box"]["state"] == "live"
    assert client.get("/api/fleet/box/history").json()["points"] == []


@pytest.mark.parametrize(("window", "duration"), [("15m", 900), ("1h", 3600), ("6h", 21600)])
def test_window_boundaries_summary_and_missing_metrics(window, duration):
    history = MetricsHistory()
    for sample in [
        point(NOW - duration - 1, 99), Point(NOW, 0, 60, None, None),
        Point(NOW - duration, 25, 40, None, 10), Point(NOW - 1, None, 50, None, 0),
        point(NOW + 1, 98),
    ]:
        history.record("d", sample)
    data = history.read("d", window, now=NOW)
    assert [p["ts"] for p in data["points"]] == [NOW - duration, NOW - 1, NOW]
    assert data["summary"] == {
        "cpu": {"min": 0, "max": 25, "avg": 12.5},
        "memory": {"min": 40, "max": 60, "avg": 50},
        "disk": {"min": None, "max": None, "avg": None},
        "gpu": {"min": 0, "max": 10, "avg": 5},
    }


def test_unknown_id_and_invalid_inputs(client):
    response = client.get("/api/fleet/node-1.alpha_2/history")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "device_id": "node-1.alpha_2", "window": "1h", "points": [],
        "summary": {key: {"min": None, "max": None, "avg": None} for key in ("cpu", "memory", "disk")},
    }
    for bad in ["bad..id", "bad%5Cname", "%3Csvg%3E", "white%20space", "a" * 129, "%00"]:
        assert client.get(f"/api/fleet/{bad}/history").status_code == 400
    assert client.get("/api/fleet/node/history?window=7d").status_code == 400
    assert client.get("/api/fleet/node/history?demo=1&window=").status_code == 400


@pytest.mark.parametrize("path", [
    "/api/fleet/host/history", "/api/fleet/workstation/history?demo=1", "/api/telemetry/host",
])
def test_history_requires_dashboard_access(settings, path):
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-API-Token": "wrong"}).status_code == 401
        assert client.get(path, params={"token": "wrong"}).status_code == 401


def counters():
    return {"timestamp": time.time() - 1, "cpu_pct": 12.5, "gpu_pct": 0,
            "ram": {"used": 2, "total": 8}, "disk": {"used": 2, "total": 3}}


def test_live_host_sources_share_fleet_id_and_discard_metadata(client, monkeypatch, tmp_path):
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": {"ID": "Node42", "HostName": "sample", "OS": "linux"},
    })
    # Exercise three sources in distinct buckets, independent of wall-clock phase.
    start = int(time.time()) - 20
    clock = SimpleNamespace(time=lambda: start)
    monkeypatch.setattr(metrics_history, "time", clock)
    monkeypatch.setattr(telemetry.metrics, "collect", lambda: {**counters(), "timestamp": start + 10})
    monkeypatch.setattr("nodehq.main.get_windows_telemetry", lambda **kwargs: {
        "cpu_percent": 20, "memory_percent": 30, "disk_percent": 60, "top_processes": ["hidden"],
    })
    monkeypatch.setattr(client.app.state.local_ai, "get_snapshot", AsyncMock(return_value={
        "reachable": False, "hardware": {"cpu_load_pct": 8, "unified_mem_pct": 22, "host": "hidden"},
    }))
    assert client.get("/api/telemetry/windows").is_success
    assert client.get("/api/fleet").json()["devices"][0]["id"] == "node42"
    clock.time = lambda: start + 5
    assert client.get("/api/local-ai").is_success
    clock.time = lambda: start + 10
    native = client.get("/api/telemetry/host").json()
    assert native["disk_percent"] == 66.67
    response = client.get("/api/fleet/node42/history")
    assert "hidden" not in response.text
    points = response.json()["points"]
    assert len(points) == 3 and native in points
    assert sorted(p["cpu_percent"] for p in points) == [8, 12.5, 20]
    assert response.json()["summary"]["memory"]["avg"] == 25.67
    assert response.json()["summary"]["gpu"] == {"min": 0, "max": 0, "avg": 0}


def test_unavailable_and_malformed_counters_do_not_fabricate_usage(client, monkeypatch):
    monkeypatch.setattr(telemetry.metrics, "collect", lambda: {
        "timestamp": time.time(), "cpu_pct": True, "ram": {"used": 5, "total": 0},
        "gpu_pct": float("nan"), "disk": None,
    })
    assert client.get("/api/telemetry/host").json()["cpu_percent"] is None
    assert client.get("/api/fleet/host/history").json()["points"] == []


def test_helper_poll_records_once_and_removal_forgets_history(client, tmp_path, monkeypatch):
    token = secrets.token_urlsafe(32)
    path = tmp_path / "devices.local.json"
    path.write_text(json.dumps({"helpers": {"peer": {"url": "http://127.0.0.1:8841", "token": token}}}))
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: {
        "Self": {"ID": "host", "HostName": "sample"},
        "Peer": {"p": {"ID": "peer", "HostName": "sample-peer"}},
    })
    sample = counters()
    read = AsyncMock(return_value=sample)
    monkeypatch.setattr(remote_helper.HelperStats, "_request", read)
    assert client.get("/api/fleet").is_success
    assert client.get("/api/fleet/helpers").json()["peer"]["state"] == "live"
    assert client.get("/api/fleet").is_success
    response = client.get("/api/fleet/peer/history?window=15m")
    assert token not in response.text and "127.0.0.1" not in response.text
    assert response.json()["points"] == [{
        "ts": sample["timestamp"], "cpu_percent": 12.5, "memory_percent": 25,
        "disk_percent": 66.67, "gpu_percent": 0,
    }]
    read.assert_awaited_once()
    path.write_text("{}")
    assert client.get("/api/fleet").is_success
    assert client.get("/api/fleet/peer/history").json()["points"] == []


@pytest.mark.anyio
async def test_stale_failed_repeated_and_replaced_helper_results(monkeypatch, tmp_path):
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "absent.json"))
    history = MetricsHistory()
    helpers = remote_helper.HelperStats(history=history)
    pair = remote_helper.pairing({"url": "http://127.0.0.1", "token": secrets.token_urlsafe(32)})
    assert pair is not None
    entries = {"peer": pair}
    monkeypatch.setattr(helpers, "_config", lambda: entries.copy())
    await helpers.attach([{"id": "peer", "hostname": "box"}])
    first = counters()
    request = AsyncMock(side_effect=[
        first, dict(first), {**first, "timestamp": time.time() - 100}, TimeoutError(),
    ])
    monkeypatch.setattr(helpers, "_request", request)
    for state in ["live", "live", "stale", "offline"]:
        helpers.next_poll = 0
        assert (await helpers.poll())["peer"]["state"] == state
    assert request.await_count == 4
    assert len(history.read("peer")["points"]) == 1

    async def replaced(*args):
        entries.clear()
        await helpers._refresh()
        return counters()

    monkeypatch.setattr(helpers, "_request", replaced)
    helpers.next_poll = 0
    assert await helpers.poll() == {}
    assert history.read("peer")["points"] == []


@pytest.mark.anyio
@pytest.mark.parametrize("recovery", ["unchanged", "removed", "rotated"])
async def test_config_uncertainty_suspends_polling_without_forgetting(monkeypatch, tmp_path, recovery):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    pair = {"url": "http://127.0.0.1", "token": secrets.token_urlsafe(32)}
    config = json.dumps({"helpers": {"peer": pair}})
    path.write_text(config)
    history = MetricsHistory()
    helpers = remote_helper.HelperStats(history=history)
    devices = [{"id": "peer", "hostname": "box"}]
    sample = counters()
    request = AsyncMock(return_value=sample)
    monkeypatch.setattr(helpers, "_request", request)
    await helpers.attach(devices)
    assert (await helpers.poll())["peer"]["state"] == "live"
    before = history.read("peer")["points"]
    assert len(before) == 1

    confirmed = helpers.targets.copy()
    with monkeypatch.context() as patch:
        patch.setattr(helpers, "_read", AsyncMock(side_effect=TimeoutError()))
        await helpers.attach(devices)
    assert "helper" not in devices[0] and helpers.suspended
    assert helpers.targets == confirmed and set(confirmed) == {"peer"}
    assert history.read("peer")["points"] == before
    with monkeypatch.context() as patch:
        patch.setattr(helpers, "_load", lambda: ({}, None))
        assert await helpers.poll() == {}
    path.write_text("{")
    assert await helpers.poll() == {}
    request.assert_awaited_once()
    assert helpers.suspended and helpers.targets == confirmed
    assert history.read("peer")["points"] == before

    if recovery == "rotated":
        pair["token"] = secrets.token_urlsafe(32)
        config = json.dumps({"helpers": {"peer": pair}})
    path.write_text("{}" if recovery == "removed" else config)
    await helpers.attach(devices)
    if recovery == "unchanged":
        assert (await helpers.poll())["peer"]["state"] == "live"
        assert request.await_count == 2
        assert history.read("peer")["points"] == before
    else:
        assert history.read("peer")["points"] == []
        if recovery == "rotated":
            assert devices[0]["helper"] == {"state": "pending"}
        else:
            assert await helpers.poll() == {}


@pytest.mark.parametrize("mode", ["server", "hosted", "query"])
def test_simulated_history_is_repeatable_isolated_and_read_only(settings, monkeypatch, mode):
    def forbidden(*args, **kwargs):
        pytest.fail("Demo reached a live adapter")

    for target in ("nodehq.main.collect_host_stats", "nodehq.services.fleet.read_status",
                   "nodehq.services.remote_helper.HelperStats._request", "nodehq.services.remote_helper.read_devices"):
        monkeypatch.setattr(target, forbidden)
    cfg = replace(settings, demo_mode=mode != "query", hosted_demo=mode == "hosted")
    params = {"demo": int(mode == "query")}
    headers = {} if mode == "hosted" else {"X-API-Token": cfg.api_token}
    with TestClient(create_app(cfg), base_url="http://localhost", headers=headers) as client:
        url = "/api/fleet/workstation/history"
        hour = client.get(url, params=params).json()
        assert hour == client.get(url, params=params).json()
        assert client.get("/api/telemetry/host", params=params).json() == hour["points"][-1]
        assert client.get("/api/fleet/unknown/history", params=params).json()["points"] == []
        peer = client.get("/api/fleet/windows-pc/history", params=params).json()
        assert peer["points"] and peer["points"] != hour["points"]
        for window, minutes in (("15m", 15), ("1h", 60), ("6h", 360)):
            data = client.get(url, params={**params, "window": window}).json()
            points = data["points"]
            assert len(points) == minutes + 1
            assert points[-1]["ts"] - points[0]["ts"] == minutes * 60
            assert points[-1] == hour["points"][-1]
            assert all(0 <= value <= 100 for p in points for k, value in p.items() if k != "ts")
            assert all(abs(a["cpu_percent"] - b["cpu_percent"]) < 8 for a, b in zip(points, points[1:]))
        if mode == "query":
            assert client.get(url).json()["points"] == []
            assert client.get("/api/fleet/host/history").json()["points"] == []
