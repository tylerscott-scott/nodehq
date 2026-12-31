from inventory_fixture import mock_inventory
import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nodehq.config import Settings
from nodehq.main import create_app
from nodehq.services import fleet, tailscale

NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)
WARN_ENV = "NODEHQ_KEY_EXPIRY_WARN_DAYS"


@pytest.fixture(autouse=True)
def isolated_fleet(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "missing.json"))
    monkeypatch.delenv("NODEHQ_ALIASES", raising=False)
    monkeypatch.delenv(WARN_ENV, raising=False)


def assert_no_times(device: dict) -> None:
    assert device["key_expiry"] is None
    assert device["key_expires_in_days"] is None
    assert device["key_expired"] is False
    assert device["key_expiry_warning"] is False
    assert device["last_seen"] is None


@pytest.mark.parametrize(("delta", "warning"), [
    (timedelta(days=-2), True),
    (timedelta(0), True),
    (timedelta(minutes=1), True),
    (timedelta(days=4, hours=6), True),
    (timedelta(days=7), True),
    (timedelta(days=7, seconds=1), False),
    (timedelta(days=90), False),
])
def test_host_and_peer_expiry_window(delta: timedelta, warning: bool) -> None:
    expiry = NOW + delta
    node = {"KeyExpiry": expiry.isoformat().replace("+00:00", "Z")}
    raw = {"Self": dict(node, ID="host"), "Peer": {"p": dict(node, ID="peer", Online=False)}}
    devices = fleet.parse_tailscale_status(raw, now=NOW.timestamp(), wol_allowlist=())["devices"]
    assert {d["id"] for d in devices} == {"host", "peer"}
    for device in devices:
        assert datetime.fromisoformat(device["key_expiry"]) == expiry
        assert device["key_expires_in_days"] == pytest.approx(delta.total_seconds() / 86400)
        assert device["key_expired"] is (delta <= timedelta(0))
        assert device["key_expiry_warning"] is warning
        assert device["last_seen"] is None


@pytest.mark.parametrize("expiry", [None, "invalid", "2026-07-01T12:00:00Z", "2026-05-31T12:00:00Z"])
def test_expired_flag_overrides_missing_or_future_expiry(monkeypatch: pytest.MonkeyPatch, expiry: str | None) -> None:
    monkeypatch.setenv(WARN_ENV, "0")
    node = {"Expired": True}
    if expiry is not None:
        node["KeyExpiry"] = expiry
    raw = {"Self": dict(node, ID="host"), "Peer": {"p": dict(node, ID="peer")}}
    devices = fleet.parse_tailscale_status(raw, now=NOW.timestamp(), wol_allowlist=())["devices"]
    assert {d["id"] for d in devices} == {"host", "peer"}
    for device in devices:
        assert device["key_expired"] is True
        assert device["key_expiry_warning"] is True
        if expiry == "2026-05-31T12:00:00Z":
            assert device["key_expiry"] == (NOW - timedelta(days=1)).isoformat()
            assert device["key_expires_in_days"] == -1
        else:
            assert device["key_expiry"] is None
            assert device["key_expires_in_days"] is None


@pytest.mark.parametrize("days", [7, 0])
def test_warning_begins_at_cutoff_on_next_snapshot(monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    monkeypatch.setenv(WARN_ENV, str(days))
    expiry = NOW + timedelta(days=days)
    raw = {"Self": {"KeyExpiry": expiry.isoformat(), "Expired": False}}
    for offset, warning in [(-1, False), (0, True)]:
        data = fleet.parse_tailscale_status(raw, now=NOW.timestamp() + offset, wol_allowlist=())
        device, = data["devices"]
        assert device["key_expiry_warning"] is warning
        assert device["key_expired"] is (warning and days == 0)


@pytest.mark.parametrize("value", [
    None, "", False, 42, [], {}, "0001-01-01T00:00:00Z", "0001-01-01T00:00:00.000+00:00",
    "2026-06-01", "2026-06-01T12:00:00", "2026-02-30T12:00:00Z", "2026-06-01T12:00:00+00:60",
    "9999-12-31T23:59:59-01:00", '<script>invalid</script>',
])
def test_disabled_or_invalid_times_are_ignored(value: object) -> None:
    raw = {"Self": {"ID": "host", "KeyExpiry": value, "LastSeen": value},
           "Peer": {"p": {"ID": "peer"}}}
    host, peer = fleet.parse_tailscale_status(raw, now=NOW.timestamp(), wol_allowlist=())["devices"]
    assert_no_times(host)
    assert_no_times(peer)


def test_offline_self_without_last_seen_has_offline_label() -> None:
    raw = {"Self": {"ID": "host", "Online": False}}
    host, = fleet.parse_tailscale_status(raw, now=NOW.timestamp(), wol_allowlist=())["devices"]
    assert host["is_self"] and host["status"] == "offline"
    assert host["status_label"] == "Offline"
    assert_no_times(host)


def test_last_seen_is_independent_of_connection_and_expiry() -> None:
    raw = {"Peer": {
        "a": {"ID": "a", "Online": True, "LastSeen": "2026-06-01T05:46:00.123456789-06:00",
              "KeyExpiry": "invalid"},
        "b": {"ID": "b", "Online": False, "Active": True, "LastSeen": "2026-06-01T11:46:00Z",
              "KeyExpiry": "2026-06-08T14:00:00+02:00"},
        "c": {"ID": "c", "Online": False, "LastSeen": "invalid", "KeyExpiry": "2026-06-01T08:00:00Z"},
    }}
    data = fleet.parse_tailscale_status(raw, now=NOW.timestamp(), wol_allowlist=())
    a, b, c = data["devices"]
    assert a["status"] == "online" and b["status"] == "offline"
    assert b["status_label"] == "Offline"
    assert data["summary"]["offline"] == 2 and data["summary"]["idle"] == 0
    assert datetime.fromisoformat(a["last_seen"]) == NOW - timedelta(minutes=14) + timedelta(microseconds=123456)
    assert a["key_expiry_warning"] is False
    assert datetime.fromisoformat(b["last_seen"]) == NOW - timedelta(minutes=14)
    assert b["key_expires_in_days"] == 7 and b["key_expiry_warning"] is True
    assert c["last_seen"] is None and c["key_expiry_warning"] is True


@pytest.mark.parametrize(("setting", "days", "warn"), [
    ("14", 10, True), ("3", 4, False), ("0", 1, False), ("0", -1, True),
    ("-1", 6, True), ("", 7, True), ("invalid", 8, False), ("NaN", 4, True),
])
def test_custom_warning_window(monkeypatch: pytest.MonkeyPatch, setting: str, days: int, warn: bool) -> None:
    monkeypatch.setenv(WARN_ENV, setting)
    raw = {"Self": {"KeyExpiry": (NOW + timedelta(days=days)).isoformat()}}
    device, = fleet.parse_tailscale_status(raw, now=NOW.timestamp(), wol_allowlist=())["devices"]
    assert device["key_expiry_warning"] is warn


def stub_status_cli(monkeypatch: pytest.MonkeyPatch, primary: dict, app: dict | None = None) -> None:
    def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
        assert cmd[1:] == ["status", "--json"]
        payload = app if cmd[0] == tailscale.MAC_APP_CLI else primary
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload))

    monkeypatch.setattr(tailscale, "tailscale_cli", lambda: "tailscale")
    monkeypatch.setattr(tailscale, "_executable", lambda path: app is not None)
    monkeypatch.setattr("nodehq.services.map_overlays.local_network", lambda: (None, None))
    monkeypatch.setattr(tailscale.subprocess, "run", run)


@pytest.mark.parametrize("evidence", [
    {"Expired": True},
    {"Expired": True, "KeyExpiry": "2099-01-01T00:00:00Z"},
    {"KeyExpiry": "2000-01-01T00:00:00Z"},
])
def test_cli_expired_host_is_offline_without_cached_peers(monkeypatch: pytest.MonkeyPatch, evidence: dict) -> None:
    stub_status_cli(monkeypatch, {
        "BackendState": "NeedsLogin",
        "Self": {"ID": "host", "Online": True, "PublicKey": "omit-marker", **evidence},
        "Peer": {"p": {"ID": "cached-marker", "Online": True}},
        "MagicDNSSuffix": "old-marker.example.test",
    })
    assert tailscale.read_status() is None
    data = fleet.get_fleet_status(wol_allowlist=())[0]
    host, = data["devices"]
    assert host["id"] == "host" and host["is_self"]
    assert host["status"] == "offline" and host["status_label"] == "Offline"
    assert host["key_expired"] and host["key_expiry_warning"]
    assert data["summary"]["offline"] == 1 and data["summary"]["online"] == 0
    assert data["tailnet"] == "unavailable" and "expired" in data["notice"]
    assert "marker" not in json.dumps(data)


@pytest.mark.parametrize(("state", "host"), [
    ("NeedsLogin", None),
    ("NeedsLogin", {}),
    ("NeedsLogin", {"Expired": "true", "KeyExpiry": "invalid"}),
    ("NeedsLogin", {"KeyExpiry": "0001-01-01T00:00:00Z"}),
    ("NeedsLogin", {"KeyExpiry": "2099-01-01T00:00:00Z"}),
    ("Stopped", {"Expired": True}),
])
def test_cli_unconfirmed_expiry_stays_unavailable(
    monkeypatch: pytest.MonkeyPatch, state: str, host: dict | None,
) -> None:
    stub_status_cli(monkeypatch, {"BackendState": state, "Self": host, "Peer": {"p": {"Online": True}}})
    assert fleet.get_fleet_status(wol_allowlist=())[0]["devices"] == []


def test_cli_running_app_wins_over_expired_host(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_status_cli(monkeypatch, {"BackendState": "NeedsLogin", "Self": {"Expired": True}},
                    {"BackendState": "Running", "Self": {"ID": "active"}})
    host, = fleet.get_fleet_status(wol_allowlist=())[0]["devices"]
    assert host["id"] == "active" and host["status"] == "online"
    assert not host["key_expiry_warning"]


def test_live_endpoint_only_returns_normalized_times(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = {"Self": {"ID": "host", "KeyExpiry": "invalid-marker", "PublicKey": "omit-marker"},
           "Peer": {"p": {"ID": "p", "LastSeen": "2026-06-01T11:46:00Z", "KeyExpiry": "invalid-marker"}}}
    monkeypatch.setattr(fleet, "read_status", lambda: raw)
    response = client.get("/api/fleet?demo=0")
    assert response.status_code == 200
    assert "marker" not in response.text
    host, peer = response.json()["devices"]
    assert_no_times(host)
    assert datetime.fromisoformat(peer["last_seen"]) == NOW - timedelta(minutes=14)


@pytest.mark.parametrize("status", [None, {"Self": {"ID": "host"}}])
def test_unjoined_lan_has_no_timestamps(monkeypatch: pytest.MonkeyPatch, status: dict | None) -> None:
    monkeypatch.setattr(fleet, "read_status", lambda: status)
    mock_inventory(monkeypatch, {"lan_devices": [{"id": "desk"}]})
    devices = fleet.get_fleet_status(wol_allowlist=())[0]["devices"]
    lan = next(d for d in devices if d["id"] == "desk")
    assert lan["status"] == "not_joined"
    assert_no_times(lan)


@pytest.mark.parametrize("hosted", [False, True])
def test_forced_demo_uses_only_sample_times(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, hosted: bool,
) -> None:
    def unexpected() -> None:
        pytest.fail("Demo must not consult host status or local devices")

    monkeypatch.setattr(fleet, "read_status", unexpected)
    monkeypatch.setattr(fleet, "_local_config", unexpected)
    monkeypatch.setenv(WARN_ENV, "0")
    cfg = replace(settings, demo_mode=True, hosted_demo=hosted, windows_agent_hostname="private-marker")
    client = TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token})
    response = client.get("/api/fleet?demo=0")
    assert response.status_code == 200
    assert "private-marker" not in response.text
    data = response.json()
    assert data["mode"] == "demo"
    assert data["summary"] == {"total": 6, "online": 3, "idle": 1, "offline": 1, "not_joined": 1}
    snapshot = data["updated_at"]
    warning, = [d for d in data["devices"] if d["key_expiry_warning"]]
    assert warning["key_expires_in_days"] == 4
    assert abs(datetime.fromisoformat(warning["key_expiry"]).timestamp() - snapshot - 4 * 86400) < 0.01
    offline, = [d for d in data["devices"] if d["status"] == "offline"]
    assert abs(snapshot - datetime.fromisoformat(offline["last_seen"]).timestamp() - 14 * 60) < 0.01
    assert offline["latency_ms"] is None
    for device in data["devices"]:
        if device not in (warning, offline):
            assert_no_times(device)
    topology = client.get("/api/fleet/topology?demo=0").json()
    assert next(n for n in topology["nodes"] if n["id"] == offline["id"])["status"] == "offline"
    assert all(link["to"] != offline["id"] for link in topology["links"])
