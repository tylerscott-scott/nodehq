"""Synthetic update sources only. No package, daemon or registry access."""

from colorsys import rgb_to_hsv
from dataclasses import replace
from datetime import datetime
import json
import plistlib
import re
import secrets
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from fastapi.testclient import TestClient
from status_palette import STATUS_RGB
import pytest

from helper_network import authorized, network, reply, sample
from nodehq.helper import __main__ as cli, local_http, metrics
from nodehq.helper import updates as collector
from nodehq.helper.updates import _docker_request, _tailscale
from nodehq.main import STATIC_DIR, create_app
from nodehq.services import fleet, remote_helper, telemetry, updates


@pytest.fixture
def machine(monkeypatch, tmp_path):
    clock = SimpleNamespace(time=lambda: 1_800_000_000, monotonic=lambda: 100)
    monkeypatch.setattr(collector, "time", clock)
    monkeypatch.setattr(collector, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(collector, "Path", lambda path: tmp_path / path.rsplit("/", 1)[-1])
    monkeypatch.setattr(collector, "_probes", {name: collector.Probe() for name in collector._probes})
    monkeypatch.setattr(collector, "_tailscale", lambda: collector.tailscale_info({"Version": "1.80.2"}))
    monkeypatch.setattr(collector, "docker_summary", Mock(return_value=None))
    (tmp_path / "os-release").write_text('ID=ubuntu\nVERSION_ID="24.04"\nVERSION="24.04.1 LTS (Noble)"\n')
    (tmp_path / "uptime").write_text("7212.75 9213.01\n")
    (tmp_path / "updates-available").write_text("  12 updates can be applied immediately.\n")
    return clock


@pytest.mark.parametrize(("text", "count"), [
    ("1 update can be applied immediately.", 1),
    ("0 updates can be applied immediately.", 0),
    ("\n  21 packages can be updated.\n5 updates are security updates.", 21),
    ("9 updates are security updates.", None), ("unavailable", None), ("", None),
    ("-1 updates can be applied immediately.", None),
])
def test_linux_pending(text, count):
    assert collector.linux_pending(text) == count


def test_linux_os_uptime_and_reboot_marker(machine, tmp_path):
    (tmp_path / "reboot-required").touch()
    info = collector.collect_updates(1)
    assert info["os"] == {"name": "Ubuntu", "version": "24.04.1 LTS", "pending_updates": 12}
    assert info["uptime_seconds"] == 7212
    assert datetime.fromisoformat(info["boot_time"]).timestamp() == int(machine.time() - 7212.75)
    assert info["reboot_required"] is True
    (tmp_path / "reboot-required").unlink()
    assert collector._reboot_required() is False
    assert updates.validate_updates(info, machine.time()) == info
    assert telemetry.collect_host_telemetry()["updates"] == info


def test_missing_and_malformed_files(machine, tmp_path):
    (tmp_path / "os-release").write_text('ID=private\nVERSION_ID="do not send"')
    (tmp_path / "updates-available").unlink()
    (tmp_path / "uptime").write_text("nan")
    info = collector.collect_updates(1)
    assert info["os"] == {"name": "Linux", "version": None, "pending_updates": None}
    assert info["boot_time"] is info["uptime_seconds"] is None
    assert info["reboot_required"] is False
    assert info["tailscale"]["version"] == "1.80.2"
    assert "private" not in json.dumps(info)


def test_macos_cached_plists_only(machine, tmp_path):
    collector.sys.platform = "darwin"
    (tmp_path / "SystemVersion.plist").write_bytes(plistlib.dumps({"ProductVersion": "15.2"}))
    cache = tmp_path / "com.apple.SoftwareUpdate.plist"
    cache.write_bytes(plistlib.dumps({"RecommendedUpdates": [{"Title": "private"}, {}]}, fmt=plistlib.FMT_BINARY))
    assert collector._os_info() == {"name": "macOS", "version": "15.2", "pending_updates": 2}
    assert collector.mac_pending({"LastUpdatesAvailable": 0}) == 0
    assert collector.mac_pending({"LastUpdatesAvailable": True}) is None
    cache.write_bytes(b"not a plist")
    assert collector._os_info()["pending_updates"] is None
    assert collector._reboot_required() is None


def test_windows_build_number(machine):
    collector.sys.platform = "win32"
    collector.sys.getwindowsversion = lambda: SimpleNamespace(major=10, build=22631, product_type=1)
    assert collector._os_info() == {"name": "Windows", "version": "11", "pending_updates": None}


@pytest.mark.parametrize(("node", "status", "version", "flag"), [
    ({"Hostinfo": {"IPNVersion": "1.9.1-tbuild"}}, {"ClientVersion": {"LatestVersion": "1.10.0"}}, "1.9.1", True),
    ({"HostInfo": {"TailscaleVersion": "v1.88.1"}}, {"LatestVersion": "1.80.2"}, "1.88.1", False),
    ({}, {"Version": "1.88.1-tbuild+gabc", "ClientVersion": {"RunningLatest": True}}, "1.88.1", False),
    ({"Version": "1.80.2", "UpdateAvailable": True}, {}, "1.80.2", True),
    ({"Version": "1.80.2", "Hostinfo": {"IPNVersion": "1.78.1", "UpdateAvailable": True}},
     {}, "1.80.2", None),
    ({"HostInfo": {"TailscaleVersion": "1.80.2"}},
     {"Version": "1.78.1", "ClientVersion": {"UrgentSecurityUpdate": True}}, "1.80.2", None),
    ({"Version": "1.80.2"}, {"Version": "1.78.1", "LatestVersion": "1.88.0"}, "1.80.2", None),
    ({"Version": "1.80.2", "Hostinfo": {"Version": "1.78.1", "ClientVersion": {"RunningLatest": True}}},
     {"Version": "v1.80.2-tbuild", "ClientVersion": {"UpdateAvailable": True}}, "1.80.2", True),
    ({"Version": "1.80.2"}, {}, "1.80.2", None),
    ({"Version": "1.2.3 private", "UpdateAvailable": "yes", "Hostinfo": []}, {}, None, None),
])
def test_tailscale_advice(node, status, version, flag):
    assert collector.tailscale_info(node, status) == {"version": version, "update_available": flag}


def test_docker_age_uses_running_images_and_one_deadline(monkeypatch):
    monkeypatch.setattr(collector.shutil, "which", lambda name: name if name == "docker" else None)
    monkeypatch.setattr(collector, "time", SimpleNamespace(time=lambda: 10 * 86400, monotonic=lambda: 5))
    get = Mock(side_effect=[
        [{"ImageID": "a", "Names": ["private"]}, {"ImageID": "b"}, {"ImageID": "b"}],
        [{"Id": "a", "Created": 7 * 86400}, {"Id": "b", "Created": 2 * 86400},
         {"Id": "unused", "Created": 1}],
    ])
    monkeypatch.setattr(collector, "_docker_get", get)
    assert collector.docker_summary() == {"running": 3, "oldest_image_age_days": 8}
    assert [c.args for c in get.call_args_list] == [("containers", 6.5), ("images", 6.5)]


def test_docker_only_gets_local_lists_on_older_engine(monkeypatch):
    monkeypatch.setattr(collector.shutil, "which", lambda _: "docker")
    send = Mock(side_effect=[None, b'[{"ImageID":"a"}]', None, b'[]'])
    monkeypatch.setattr(collector, "_docker_request", send)
    assert collector.docker_summary() == {"running": 1, "oldest_image_age_days": None}
    assert [c.args[0].splitlines()[0] for c in send.call_args_list] == [
        b"GET /v1.44/containers/json HTTP/1.1", b"GET /containers/json HTTP/1.1",
        b"GET /v1.44/images/json HTTP/1.1", b"GET /images/json HTTP/1.1",
    ]
    assert len({c.args[1] for c in send.call_args_list}) == 1


@pytest.mark.parametrize("response", [TimeoutError(), ConnectionRefusedError(), PermissionError(), ValueError()])
def test_docker_unavailable(monkeypatch, response):
    get = Mock(side_effect=response)
    monkeypatch.setattr(collector, "_docker_get", get)
    monkeypatch.setattr(collector.shutil, "which", lambda _: None)
    assert collector.docker_summary() is None
    get.assert_not_called()
    monkeypatch.setattr(collector.shutil, "which", lambda _: "docker")
    assert collector.docker_summary() is None
    get.assert_called_once()
    get.side_effect = None
    get.return_value = []
    assert collector.docker_summary() == {"running": 0, "oldest_image_age_days": None}


def test_probe_ttl_and_advancing_uptime(machine, tmp_path):
    first = collector.collect_updates(1)
    (tmp_path / "updates-available").write_text("0 updates can be applied immediately.")
    machine.time = lambda: 1_800_000_060
    machine.monotonic = lambda: 999
    cached = collector.collect_updates(1)
    assert first["boot_time"] == cached["boot_time"]
    assert cached["uptime_seconds"] == first["uptime_seconds"] + 60
    assert cached["os"]["pending_updates"] == 12
    collector.docker_summary.assert_called_once()
    machine.monotonic = lambda: 1000
    assert collector.collect_updates(1)["os"]["pending_updates"] == 0
    assert collector.docker_summary.call_count == 2


def test_stalled_probe_single_flight_discards_late_result(machine):
    release = Event()
    probe = collector.Probe()
    read = Mock(side_effect=lambda: release.wait(2))
    first = probe.start(read)
    try:
        machine.monotonic = lambda: 100 + collector.TTL + 1
        assert probe.start(read) is first
    finally:
        release.set()
    assert first.result(1) is None
    read.assert_called_once()


@pytest.mark.parametrize("state", ["offline", "stale", "pending"])
def test_unavailable_helper_never_supplies_current_badge(state, monkeypatch):
    forbidden = Mock(side_effect=AssertionError)
    monkeypatch.setattr(collector, "collect_updates", forbidden)
    device = {"id": "remote", "os": "Windows 11 · Local",
              "helper": {"state": state, "updates": updates.demo_updates("mini-pc")}}
    info = updates.for_device(device, demo=False)
    assert info["os"] == {"name": "Windows", "version": "11", "pending_updates": None}
    assert info["boot_time"] is info["containers"] is info["reboot_required"] is None
    assert updates.update_count(info) is None
    forbidden.assert_not_called()


def test_ambiguous_fleet_id_is_not_resolved(client, monkeypatch, tmp_path):
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(fleet, "read_status", lambda: {
        "Self": {"ID": "HOST", "HostName": "lab"},
        "Peer": {"p": {"ID": "host", "HostName": "box"}},
    })
    monkeypatch.setattr(collector, "collect_updates", Mock(side_effect=AssertionError))
    assert client.get("/api/fleet/host/updates").status_code == 404


def test_helper_optional_extension_and_legacy_metrics(machine, monkeypatch):
    machine.time = remote_helper.time.time
    for name, value in (("cpu_pct", 10), ("ram", (1, 2)), ("disk", (2, 3)), ("gpu_pct", None)):
        monkeypatch.setattr(metrics._workers[name], "submit",
                            lambda read, value=value: (collector.Probe().start(lambda: value), float("inf")))
    collector.collect_updates(1)
    data = metrics.collect()
    assert remote_helper.validate(data)["updates"]["os"]["pending_updates"] == 12
    assert len(json.dumps(data)) < remote_helper.MAX_BYTES
    data.pop("updates")
    assert "updates" not in remote_helper.validate(data)


@pytest.mark.parametrize(("group", "key", "bad"), [
    ("os", "name", "private"), ("os", "version", "private"), ("os", "pending_updates", False),
    ("tailscale", "version", "1.2.3-private"), ("tailscale", "update_available", 1),
    ("containers", "running", -1), ("containers", "names", ["private"]),
    (None, "boot_time", "private"), (None, "uptime_seconds", True), (None, "reboot_required", "yes"),
])
def test_unsafe_extension_never_forwarded(group, key, bad):
    info = updates.demo_updates("mini-pc")
    (info[group] if group else info)[key] = bad
    sample = metrics.collect(metrics.Providers(lambda: 10, lambda: (1, 2), lambda: 0, lambda: (1, 2)))
    clean = remote_helper.validate({**sample, "updates": info})
    assert "updates" not in clean and clean["cpu_pct"] == 10


@pytest.mark.parametrize("mode", ["query", "forced", "hosted"])
def test_demo_isolation(settings, monkeypatch, mode):
    forbidden = Mock(side_effect=AssertionError("unexpected live adapter"))
    monkeypatch.setattr(collector, "collect_updates", forbidden)
    monkeypatch.setattr(fleet, "read_status", forbidden)
    monkeypatch.setattr(remote_helper.HelperStats, "attach", forbidden)
    cfg = replace(settings, demo_mode=mode != "query", hosted_demo=mode == "hosted")
    params = {"demo": int(mode == "query")}
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        cards = client.get("/api/fleet", params=params).json()["devices"]
        assert next(d for d in cards if d["id"] == "gaming-pc")["name"] == "Alienware PC"
        for device in cards:
            res = client.get(f"/api/fleet/{device['id']}/updates", params=params)
            assert res.status_code == 200 and res.headers["Cache-Control"] == "no-store"
            info = res.json()
            assert info["mode"] == "demo" and device["update_count"] == info["update_count"]
            if device["id"] == "mini-pc":
                assert info["update_count"] == 6 and info["reboot_required"] is True
                assert info["containers"]["running"] == 7
            if device["id"] == "iphone":
                assert info["containers"] is None and info["update_count"] == 0
        assert client.get("/api/fleet/missing/updates", params=params).status_code == 404
    forbidden.assert_not_called()


def test_auth_precedes_discovery(settings, monkeypatch):
    read = Mock(side_effect=AssertionError)
    monkeypatch.setattr(fleet, "read_status", read)
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        for query in ("", "?demo=1"):
            assert client.get("/api/fleet/workstation/updates" + query).status_code == 401
        assert client.post("/api/fleet/workstation/updates", headers={
            "X-API-Token": settings.api_token, "Origin": "http://localhost",
        }).status_code == 405
    read.assert_not_called()


def test_live_peer_ownership_badges_and_unpairing(client, monkeypatch, tmp_path, machine):
    path = tmp_path / "devices.local.json"
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))
    token = secrets.token_urlsafe(32)
    path.write_text(json.dumps({"helpers": {"peer": {"url": "http://127.0.0.1:8841", "token": token}}}))
    monkeypatch.setattr(fleet, "read_status", lambda: {
        "Self": {"ID": "host", "HostName": "lab", "OS": "linux"},
        "Version": "1.80.2", "ClientVersion": {"LatestVersion": "1.82.0"},
        "Peer": {"a": {"ID": "peer", "HostName": "box", "OS": "windows"},
                 "b": {"ID": "phone", "HostName": "phone", "OS": "iOS",
                       "Hostinfo": {"Version": "1.70.0"}}},
    })
    collector.collect_updates(1)
    snapshot = {"updates": updates.demo_updates("windows-pc"), **sample()}

    async def respond(host, request):
        assert authorized(request, token)
        return reply(json.dumps(snapshot).encode())

    writes = network(monkeypatch, respond)
    host = client.get("/api/fleet/host/updates").json()
    assert host["update_count"] == 13 and host["os"]["name"] == "Ubuntu"
    phone = client.get("/api/fleet/phone/updates").json()
    assert phone["tailscale"] == {"version": "1.70.0", "update_available": None}
    assert phone["boot_time"] is None and phone["update_count"] is None
    assert not writes
    peer = client.get("/api/fleet/peer/updates").json()
    assert peer["os"]["name"] == "Windows" and peer["update_count"] == 1
    assert peer["helper"]["timestamp"] == snapshot["timestamp"]
    assert peer["helper"]["state"] == "live" and 0 < peer["helper"]["fresh_ms"] <= 30000
    assert token not in str(peer)
    devices = client.get("/api/fleet").json()["devices"]
    card = next(d for d in devices if d["id"] == "peer")
    assert card["update_count"] == 1
    assert peer["helper"]["series"] == card["helper"]["series"]
    assert peer["helper"]["series"]
    path.write_text("{}")
    unpaired = client.get("/api/fleet/peer/updates").json()
    assert unpaired["helper"] is None
    assert unpaired["boot_time"] is None and unpaired["tailscale"]["version"] is None
    assert writes == ["127.0.0.1"]


@pytest.mark.parametrize("is_self", [True, False])
@pytest.mark.parametrize(("other_version", "expected"), [("1.80.2", True), ("1.78.1", None), (None, None)])
def test_advice_requires_matching_versions(monkeypatch, is_self, other_version, expected):
    current = {"version": "1.80.2", "update_available": None}
    other = {"version": other_version, "update_available": True}
    info = updates.demo_updates("iphone")
    info["tailscale"] = other if is_self else current
    monkeypatch.setattr(collector, "collect_updates", lambda timeout: info)
    device = {"is_self": is_self, "tailscale": current if is_self else other,
              "helper": {"state": "live", "updates": info}}
    result = updates.for_device(device, demo=False)
    assert result["tailscale"] == {"version": "1.80.2", "update_available": expected}
    assert updates.update_count(result) == int(expected is True)


@pytest.mark.parametrize(("boot", "uptime", "valid"), [
    ("2026-01-01T00:00:00+00:00", 60, True),
    ("2026-01-01T00:00:00+00:00", 58, True),
    ("2026-01-01T00:00:00+00:00", 57, False),
    ("2026-01-01T00:00:00+00:00", 61, False),
    ("2026-01-01T00:01:01+00:00", 0, False),
    ("2026-01-01T01:00:00+01:00", 60, False),
    ("2026-01-01T00:00:00Z", 60, False),
    ("2026-01-01T00:00:00", 60, False),
])
def test_helper_boot_matches_sample(boot, uptime, valid):
    info = {**updates.demo_updates("iphone"), "boot_time": boot, "uptime_seconds": uptime}
    stamp = datetime.fromisoformat("2026-01-01T00:01:00.5+00:00").timestamp()
    clean = remote_helper.validate({**sample(), "timestamp": stamp, "updates": info})
    assert ("updates" in clean) is valid
    assert clean["cpu_pct"] == 20


@pytest.mark.parametrize("mode", ["hosted", "forced", "query"])
def test_synthetic_windows_identity_and_uptime(settings, monkeypatch, mode):
    cfg = replace(settings, hosted_demo=mode == "hosted", demo_mode=mode != "query",
                  windows_agent_hostname="private-machine.example.invalid")
    clock = SimpleNamespace(time=lambda: updates._DEMO_START + 123)
    monkeypatch.setattr(updates, "time", clock)
    monkeypatch.setattr("nodehq.main.collect_updates", Mock(side_effect=AssertionError))
    with TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token}) as client:
        def snapshot():
            response = client.get("/api/telemetry/windows", params={"demo": int(mode == "query")})
            assert response.status_code == 200 and cfg.windows_agent_hostname not in response.text
            data = response.json()
            assert data["hostname"] == data["source_host"] == "Windows-PC"
            boot = datetime.fromisoformat(data["updates"]["boot_time"]).timestamp()
            assert data["uptime_seconds"] == data["updates"]["uptime_seconds"] == clock.time() - boot
            return boot

        first = snapshot()
        clock.time = lambda: updates._DEMO_START + 3600
        assert snapshot() == first


@pytest.mark.parametrize("stage", ["write", "read"])
@pytest.mark.parametrize("daemon", ["tailscale", "docker"])
def test_cancel_stalled_pipe(monkeypatch, windows_pipe, daemon, stage):
    windows = SimpleNamespace(platform="win32")
    monkeypatch.setattr(cli, "sys", windows)
    monkeypatch.setattr(collector, "sys", windows)
    monkeypatch.setattr(local_http, "time", SimpleNamespace(monotonic=lambda: 10))
    monkeypatch.setattr(collector, "time", local_http.time)
    monkeypatch.setattr(cli, "time", local_http.time)
    windows_pipe.WaitForSingleObject.side_effect = [258] if stage == "write" else [0, 258]
    # Run directly in the probe worker. A nested timeout thread must never start.
    monkeypatch.setattr(cli, "threading", Mock(Thread=Mock(side_effect=AssertionError)))
    if daemon == "tailscale":
        assert _tailscale() == {"version": None, "update_available": None}
    else:
        with pytest.raises(TimeoutError):
            _docker_request(b"GET /containers/json", 11.5)
    path, _, _, _, _, flags, _ = windows_pipe.CreateFile.call_args.args
    assert flags & 0x40000000
    if daemon == "docker":
        assert path == r"\\.\pipe\docker_engine" and flags & 0x00100000
    else:
        assert path == cli.DAEMON_PIPE
    assert windows_pipe.WaitForSingleObject.call_args.args[1] == 1500
    stalled = windows_pipe.operations[-1]
    stalled.cancel.assert_called_once_with()
    stalled.GetOverlappedResult.assert_called_once_with(True)
    windows_pipe.CloseHandle.assert_called_once_with(42)


def test_docker_trickle_cannot_reset_deadline(monkeypatch, tmp_path):
    clock = SimpleNamespace(now=10)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(collector, "time", clock)
    monkeypatch.setattr(local_http, "time", clock)
    monkeypatch.setattr(collector, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(collector, "Path", lambda _: tmp_path)
    conn = MagicMock()
    conn.__enter__.return_value = conn
    monkeypatch.setattr(local_http.socket, "socket", Mock(return_value=conn))
    chunks = iter([b"HTTP/1.1 200 OK\r\n", b"Content-Length: 2\r\n\r\n", b"[", b"]"])

    def receive(buffer):
        chunk = next(chunks)
        clock.now += 0.5
        buffer[:len(chunk)] = chunk
        return len(chunk)

    conn.recv_into.side_effect = receive
    with pytest.raises(TimeoutError):
        _docker_request(b"GET /containers/json", 11.5)
    assert conn.recv_into.call_count == 3
    assert [c.args[0] for c in conn.settimeout.call_args_list] == [1.5, 1.5, 1.5, 1, 0.5]
    conn.__exit__.assert_called_once()


@pytest.mark.parametrize("asset", ["styles.css", "updates-panel.css", "app.js"])
def test_dashboard_palette_excludes_orange_and_purple(asset):
    source = (STATIC_DIR / asset).read_text()
    colors = [tuple(bytes.fromhex(value)) for value in re.findall(r"#([a-fA-F0-9]{6})(?:[a-fA-F0-9]{2})?\b", source)]
    colors.extend(tuple(map(int, values)) for values in re.findall(
        r"rgba?\((\d+)[, ]+(\d+)[, ]+(\d+)", source
    ))
    assert colors
    for rgb in colors:
        hue, saturation, _ = rgb_to_hsv(*(channel / 255 for channel in rgb))
        if saturation:
            degrees = hue * 360
            assert tuple(rgb) in STATUS_RGB or not (15 <= degrees <= 55 or 245 <= degrees <= 315), (asset, rgb)
