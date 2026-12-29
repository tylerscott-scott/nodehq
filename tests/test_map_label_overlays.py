"""Network map and fleet share the same private, measurement-only label sources."""

from dataclasses import replace
import json
from pathlib import Path
import re
import subprocess
import time

from fastapi.testclient import TestClient
import pytest

from nodehq.main import create_app
from nodehq.services import fleet, map_overlays as overlays
from nodehq.services.v2_hub import NodeHQV2Manager

FIELDS = ("hostname", "ip", "wifi_rssi_dbm", "latency_ms", "mac_address")
RAW_ADDRESS = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.I)
WIRELESS = """Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE
 face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22
 wlan0: 0000   70.  -41.  -95.   0  0  0  0  0  0
 wlp2s0: 0000   37.  -73  -99    0  0  0  0  0  0
"""


def test_wireless_reads_level_only_on_default_interface(monkeypatch):
    assert overlays.parse_linux_wireless(WIRELESS) == -41
    assert overlays.parse_linux_wireless(WIRELESS, "wlp2s0") == -73
    assert overlays.parse_linux_wireless(WIRELESS, "eth0") is None
    files = {
        "/proc/net/route": "wlan0 00000000 0 0003 0 0 600 00000000\neth0 00000000 0 0003 0 0 100 00000000",
        "/proc/net/wireless": WIRELESS,
        "/sys/class/net/eth0/address": "02:00:00:00:00:12",
    }
    monkeypatch.setattr(overlays, "_read", lambda path: files.get(path, ""))
    assert overlays._linux_network() == (None, "02:00:00:00:00:12")
    files["/proc/net/route"] = files["/proc/net/route"].splitlines()[0]
    assert overlays._linux_network() == (-41, None)
    files.clear()
    assert overlays._linux_network() == (None, None)


@pytest.mark.parametrize("level", ["0.", "190", "-128.", "--50", "nan", "41.", "-5.5", ""])
def test_invalid_signal_is_not_dbm(level):
    assert overlays.parse_linux_wireless(f"wlan0: 0000 70. {level} -95.") is None


def test_mac_only_reads_current_network_and_handles_timeout(monkeypatch):
    report = {"SPAirPortDataType": [{"spairport_airport_interfaces": [{
        "_name": "en1",
        "spairport_current_network_information": {"spairport_signal_noise": "-64 dBm / -92 dBm"},
        "spairport_other_local_wireless_networks": [{"spairport_signal_noise": "-31 dBm / -92 dBm"}],
    }]}]}
    outputs = {"route": "  interface: en1", "ifconfig": "ether 02:00:00:00:00:12",
               "system_profiler": json.dumps(report)}

    def run(args, **kwargs):
        assert 0 < kwargs["timeout"] <= 1.5
        name = args[0].split("/")[-1]
        if name not in outputs:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return subprocess.CompletedProcess(args, 0, stdout=outputs[name])

    monkeypatch.setattr(subprocess, "run", run)
    assert overlays._mac_network() == (-64, "02:00:00:00:00:12")
    outputs["route"] = "interface: en0"
    assert overlays._mac_network()[0] is None
    outputs.pop("system_profiler")
    assert overlays._mac_network() == (None, "02:00:00:00:00:12")
    outputs.clear()
    assert overlays._mac_network() == (None, None)


def test_network_cache_expires_and_caches_missing_samples(monkeypatch):
    samples = iter([(None, None), (-50, None)])
    monkeypatch.setattr(overlays.sys, "platform", "linux")
    monkeypatch.setattr(overlays, "_linux_network", lambda: next(samples))
    monkeypatch.setattr(overlays, "_expires", 0)
    monkeypatch.setattr(overlays, "_worker", None)
    monkeypatch.setattr(overlays, "_sample", (None, None))
    assert overlays.local_network() == (None, None)
    assert overlays.local_network() == (None, None)
    assert 0 < overlays._expires - time.monotonic() <= 30
    overlays._expires = 0
    assert overlays.local_network() == (-50, None)
    assert overlays.local_network() == (-50, None)


@pytest.mark.parametrize(("field", "value", "expected"), [
    ("LatencyMs", 23.25, 23.25), ("LatencyMS", "80", 80), ("RTT", "0.09s", 90),
    ("Latency", "950µs", 0.95), ("Latency", "5.5 ms", 5.5), ("Latency", 52, None),
    ("LatencyMs", True, None), ("LatencyMs", float("nan"), None), ("LatencyMs", "inf", None),
    ("LatencyMs", -2, None), ("LatencyMs", 0, None), ("LatencyMs", "1s", None),
    ("DERPLatency", {"nyc": 0.01}, None), ("Relay", "nyc", None),
])
def test_peer_latency_requires_online_and_known_units(field, value, expected):
    assert overlays.peer_latency_ms({"Online": True, field: value}) == expected
    assert overlays.peer_latency_ms({"Online": False, field: value}) is None
    assert overlays.peer_latency_ms({field: value}) is None


@pytest.mark.parametrize(("duration", "expected"), [
    ("7ms", 7), ("0.15s", 150), ("240µs", 0.24), ("1..2ms", None), ("0ms", None), ("42", None),
])
def test_ping_duration(settings, monkeypatch, duration, expected):
    monkeypatch.setattr("nodehq.services.v2_hub.tailscale_cli", lambda: "tailscale")
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: subprocess.CompletedProcess(
        args, 0, stdout=f"pong from peer via DERP(test) in {duration}", stderr=""))
    assert NodeHQV2Manager(settings)._ping_once("peer")[0] == expected


def test_mask_helpers_are_idempotent_and_fail_closed():
    for mask, address, masked in (
        (overlays.mask_ip_for_demo, "100.64.0.12", "100.64.x.12"),
        (overlays.mask_mac_for_demo, "02-00-00-00-00-47", "xx:xx:xx:xx:xx:47"),
    ):
        assert mask(address) == mask(masked) == masked
        for bad in ("", None, "invalid", address + "/suffix"):
            assert mask(bad) is None


@pytest.mark.parametrize("mode", ["server", "request", "hosted"])
def test_demo_overlay_payload_is_masked_even_in_footers(settings, monkeypatch, mode):
    def forbidden(*args, **kwargs):
        pytest.fail("Demo attempted live access")

    for adapter in ("nodehq.services.fleet._local_config", "nodehq.services.fleet.read_status",
                    "nodehq.services.map_overlays.local_network"):
        monkeypatch.setattr(adapter, forbidden)
    for method in ("_tailscale_status_json", "peer_ping", "_schedule_pings"):
        monkeypatch.setattr(NodeHQV2Manager, method, forbidden)
    cfg = replace(settings, demo_mode=mode != "request", hosted_demo=mode == "hosted",
                  windows_agent_hostname="private-device")
    client = TestClient(create_app(cfg), base_url="http://localhost", headers={"X-API-Token": cfg.api_token})
    params = {"demo": int(mode == "request")}
    assert "private-device" not in client.get("/api/telemetry/windows", params=params).text
    if mode != "hosted":
        wake = client.post("/api/fleet/wol", params=params, json={"device_id": "windows-pc"})
        assert wake.status_code == 200 and not RAW_ADDRESS.search(wake.text)
    for payload, key in (
        (fleet._demo_fleet(), "devices"),
        (client.get("/api/fleet", params=params).json(), "devices"),
        (client.get("/api/fleet/topology", params=params).json(), "nodes"),
    ):
        assert payload["mode"] == "demo"
        assert not RAW_ADDRESS.search(json.dumps(payload))
        assert "private-device" not in str(payload)
        devices = {d["id"]: d for d in payload[key]}
        assert devices["workstation"]["ip"] == "100.64.x.10"
        assert devices["gaming-pc"]["mac_address"] == "xx:xx:xx:xx:xx:47"
        assert devices["gaming-pc"]["ip"] is None
        for d in devices.values():
            assert d["latency_ms"] is d["wifi_rssi_dbm"] is None
        assert all(link["latency_ms"] is None for link in payload.get("links", []))


def test_live_routes_share_fields_and_only_fresh_matching_pings(client, monkeypatch):
    raw = {
        "Self": {"ID": "self", "HostName": "local", "TailscaleIPs": ["fd00::1", "100.64.0.11"]},
        "Peer": {
            "p": {"ID": "p", "DNSName": "node.example.ts.net.", "Online": True, "TailscaleIPs": ["100.64.0.12"]},
            "q": {"ID": "q", "Online": True, "LatencyMs": 33.5, "TailscaleIPs": ["fd00::2"]},
            "off": {"ID": "off", "Online": False, "LatencyMs": 42, "TailscaleIPs": ["100.64.0.21"]},
        },
    }
    lan = [{"id": "tower", "match": ["NODE"], "mac": "02-00-00-00-00-12"},
           {"id": "desk", "lan_ip": "192.0.2.12", "mac": "02:00:00:00:00:33"},
           {"id": "bad", "mac": "invalid"}]
    monkeypatch.setattr(fleet, "_local_config", lambda: {"lan_devices": lan})
    monkeypatch.setattr(fleet, "read_status", lambda: raw)
    monkeypatch.setattr(overlays, "local_network", lambda: (-54, "02:00:00:00:00:11"))
    hub = client.app.state.v2
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw)
    targets = {}
    monkeypatch.setattr(hub, "_schedule_pings", targets.update)

    def snapshot():
        cards = {d["id"]: d for d in client.get("/api/fleet").json()["devices"]}
        topology = client.get("/api/fleet/topology").json()
        nodes = {d["id"]: d for d in topology["nodes"]}
        assert cards.keys() == nodes.keys()
        for key, card in cards.items():
            assert [card[k] for k in FIELDS] == [nodes[key][k] for k in FIELDS]
        for link in topology["links"]:
            assert link["latency_ms"] == cards[link["to"]]["latency_ms"]
        return cards

    cards = snapshot()
    assert targets == {"p": "100.64.0.12"}
    assert cards["self"]["ip"] == "100.64.0.11"
    assert cards["self"]["wifi_rssi_dbm"] == -54
    assert cards["self"]["mac_address"] == "02:00:00:00:00:11"
    assert cards["self"]["latency_ms"] is None
    assert all(d["wifi_rssi_dbm"] is None for d in cards.values() if not d["is_self"])
    assert cards["p"]["mac_address"] == "02:00:00:00:00:12"
    assert cards["p"]["hostname"] == "node.example.ts.net"
    assert cards["p"]["latency_ms"] is cards["off"]["latency_ms"] is None
    assert cards["q"]["latency_ms"] == 33.5
    assert cards["q"]["ip"] is cards["q"]["mac_address"] is cards["q"]["hostname"] is None
    assert cards["desk"]["ip"] is cards["desk"]["hostname"] is cards["bad"]["mac_address"] is None
    assert cards["desk"]["mac_address"] == "02:00:00:00:00:33"

    hub._ping_targets["p"] = "100.64.0.12"
    hub._ping_hist["p"] = [18.5]
    hub._ping_last["p"] = time.time()
    assert snapshot()["p"]["latency_ms"] == 18.5
    hub._ping_last["p"] -= 31
    assert snapshot()["p"]["latency_ms"] is None
    hub._ping_last["p"] = time.time()
    raw["Peer"]["p"]["Online"] = False
    assert snapshot()["p"]["latency_ms"] is None
    raw["Peer"]["p"].update(Online=True, TailscaleIPs=["100.64.0.33"])
    assert snapshot()["p"]["latency_ms"] is None
    monkeypatch.setattr(fleet, "read_status", lambda: None)
    fallback = client.get("/api/fleet").json()
    assert all(d["ip"] is d["wifi_rssi_dbm"] is d["latency_ms"] is None for d in fallback["devices"])
    assert next(d for d in fallback["devices"] if d["id"] == "desk")["mac_address"] == cards["desk"]["mac_address"]


@pytest.mark.parametrize("path", ["/api/fleet", "/api/fleet/topology"])
def test_overlay_routes_require_auth_even_for_request_demo(client, path):
    for suffix in ("", "?demo=1"):
        response = client.get(path + suffix, headers={"X-API-Token": "wrong"})
        assert response.status_code == 401
        assert "mac_address" not in response.text
    response = client.get(path + "?demo=1")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_map_controls_and_assets(client):
    page = client.get("/").text
    assert 'role="radiogroup" aria-label="Map labels"' in page
    assert page.index('id="map-overlays"') < page.index('id="constellation-svg"')
    assert re.findall(r'name="map-overlay" value="(\w+)"', page) == ["host", "ip", "wifi", "latency", "mac"]
    assert 'value="host" checked' in page
    for ext in ("js", "css"):
        assert f'/static/map-overlays.{ext}' in page
        assert client.get(f"/static/map-overlays.{ext}").status_code == 200
    js = client.get("/static/app.js").text
    assert 'from "./map-overlays.js"' in js and "drawMapLabels(svg" in js
    css = client.get("/static/map-overlays.css").text
    assert "prefers-reduced-motion: reduce" in css and "prefers-reduced-transparency: reduce" in css


@pytest.fixture(scope="module")
def js_labels():
    # As in the QR tests, exercise the actual JS without a DOM or a network.
    script = r"""
    import { mapLabel, latencyBand, initMapOverlays } from "./nodehq/static/map-overlays.js";
    const node = {hostname:"node.example.ts.net", status:"online", wifi_rssi_dbm:-54, latency_ms:24.5};
    const modes = ["host", "ip", "wifi", "latency", "mac"];
    function selection(saved) {
      const radios = modes.map(value => ({value}));
      let change, selected;
      const group = {
        querySelectorAll: () => radios,
        addEventListener: (_, callback) => { change = callback; },
      };
      Object.defineProperty(globalThis, "localStorage", {configurable:true, value:{
        getItem() { if (saved === null) throw Error(); return saved; },
        setItem() { throw Error(); },
      }});
      const initial = initMapOverlays(group, mode => { selected = mode; });
      radios[2].checked = true;
      change({target:radios[2]});
      return [initial, selected];
    }
    console.log(JSON.stringify({
      labels:modes.map(mode => mapLabel(node, mode)),
      absent:modes.map(mode => mapLabel({}, mode)),
      invalid:[null, 0, -1, NaN, Infinity, "10"].map(latency_ms => mapLabel({...node, latency_ms}, "latency")),
      offline:mapLabel({...node, status:"offline"}, "latency"),
      bands:[24.99,25,80,80.01].map(latencyBand),
      storage:["mac","invalid",null].map(selection),
    }));
    """
    return json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", script], cwd=Path(__file__).parents[1], timeout=10
    ))


def test_label_units_and_latency_thresholds(js_labels):
    assert js_labels["labels"] == ["node", "", "-54 dBm", "24.5 ms", ""]
    assert js_labels["absent"] == [""] * 5
    assert js_labels["invalid"] == [""] * 6
    assert js_labels["offline"] == ""
    assert js_labels["bands"] == ["low", "medium", "medium", "high"]


def test_only_known_selections_restore_and_blocked_storage_is_optional(js_labels):
    assert js_labels["storage"] == [["mac", "wifi"], ["host", "wifi"], ["host", "wifi"]]
