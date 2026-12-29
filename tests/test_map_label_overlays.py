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
        assert all(link["latency_ms"] > 0 for link in payload.get("links", []))
        assert all(link["latency_updated_at"] is not None for link in payload.get("links", []))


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


def test_ping_scheduler_skips_status_rtts_and_rotates_bounded_budget(settings, monkeypatch):
    import threading

    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(fleet, "_local_config", lambda: {})
    monkeypatch.setattr(overlays, "local_network", lambda: (None, None))
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())

    # 64 online peers that already report valid status RTTs -> zero background pings.
    raw_with_rtt = {
        "Self": {"ID": "self", "HostName": "host", "TailscaleIPs": ["100.64.10.1"], "Online": True},
        "Peer": {
            f"p{i}": {"ID": f"p{i}", "HostName": f"peer-{i}", "TailscaleIPs": [f"100.64.10.{i + 1}"],
                      "Online": True, "LatencyMs": 12.5}
            for i in range(1, 65)
        },
    }
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw_with_rtt)
    probed = []
    monkeypatch.setattr(hub, "_ping_once", lambda ip: (probed.append(ip) or (11.0, "direct")))
    hub.get_topology()
    assert probed == []

    # 64 online peers without status RTTs -> bounded rotating batch per cycle.
    raw_no_rtt = {
        "Self": {"ID": "self", "HostName": "host", "TailscaleIPs": ["100.64.10.1"], "Online": True},
        "Peer": {
            f"p{i:02d}": {"ID": f"p{i:02d}", "HostName": f"peer-{i:02d}", "TailscaleIPs": [f"100.64.10.{i + 1}"],
                          "Online": True}
            for i in range(1, 65)
        },
    }
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw_no_rtt)
    hub.get_topology()
    first_batch = list(probed)
    assert 0 < len(first_batch) == hub.PING_BATCH_LIMIT < 64
    probed.clear()
    hub.get_topology()
    second_batch = list(probed)
    assert len(second_batch) == hub.PING_BATCH_LIMIT
    assert set(first_batch).isdisjoint(second_batch)


def test_ping_caches_prune_departed_peers_and_block_late_probe_restoration(settings, monkeypatch):
    import threading

    hub = NodeHQV2Manager(settings)
    started = threading.Event()
    release = threading.Event()

    def slow_ping(ip):
        if ip == "100.64.10.2":
            started.set()
            release.wait(timeout=3)
        return 14.0, "direct"

    monkeypatch.setattr(hub, "_ping_once", slow_ping)
    hub._schedule_pings({"a": "100.64.10.2", "b": "100.64.10.3"})
    assert started.wait(timeout=3)
    # Remove peer "a" while its probe is in flight.
    hub._schedule_pings({"b": "100.64.10.3"})
    release.set()
    # Wait for the worker thread to finish.
    deadline = time.monotonic() + 3
    while hub._ping_running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not hub._ping_running
    assert "a" not in hub._ping_targets
    assert "a" not in hub._ping_last
    assert "a" not in hub._ping_hist
    assert "b" in hub._ping_targets

    # Removing "b" prunes all three caches.
    hub._schedule_pings({})
    assert hub._ping_targets == {}
    assert hub._ping_last == {}
    assert hub._ping_hist == {}


@pytest.fixture(scope="module")
def js_latency_expiry():
    script = r"""
    import {
      stampLatencyAge,
      freshLatencyMs,
      nextLatencyExpiryMs,
      mapLabel,
      resolveTopologyNode,
    } from "./nodehq/static/map-overlays.js";
    const nowMs = 1_700_000_000_000;
    const items = [{ status: "online", latency_ms: 19.5, latency_updated_at: 995 }];
    stampLatencyAge(items, 1000, nowMs);
    const second = { status: "online", latency_ms: 11.0, latency_updated_at: 1000 };
    stampLatencyAge([second], 1000, nowMs);
    const future = { status: "online", latency_ms: 9.0, _latencyMeasuredAtMs: nowMs + 5000 };
    const dupNodes = [
      { id: "nodekey:aaa", label: "worker", sub: "Direct" },
      { id: "nodekey:bbb", label: "worker", sub: "DERP nyc" },
      { id: "unique-id", label: "Mac Studio", sub: "Local" },
    ];
    console.log(JSON.stringify({
      at0: freshLatencyMs(items[0], nowMs),
      at25s: freshLatencyMs(items[0], nowMs + 25000),
      at26s: freshLatencyMs(items[0], nowMs + 26000),
      labelFresh: mapLabel(items[0], "latency", nowMs + 20000),
      labelExpired: mapLabel(items[0], "latency", nowMs + 26000),
      nextEarliest: nextLatencyExpiryMs([second, items[0]], nowMs),
      nextAfterFirstExpires: nextLatencyExpiryMs([second, { ...items[0], latency_ms: null }], nowMs + 25001),
      nextFutureSkew: nextLatencyExpiryMs([future], nowMs),
      nextNone: nextLatencyExpiryMs([{ status: "online", latency_ms: null }], nowMs),
      resolveSecondDup: resolveTopologyNode(dupNodes, "nodekey:bbb", "worker")?.id ?? null,
      resolveFirstDup: resolveTopologyNode(dupNodes, "nodekey:aaa", "worker")?.id ?? null,
      resolveAmbiguousFallback: resolveTopologyNode(dupNodes, "missing", "worker")?.id ?? null,
      resolveUniqueFallback: resolveTopologyNode(dupNodes, "old-id", "Mac Studio")?.id ?? null,
    }));
    """
    return json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", script], cwd=Path(__file__).parents[1], timeout=10
    ))


@pytest.fixture(scope="module")
def js_constellation_routing():
    script = r"""
    import { layoutConstellation, routeLink, segmentHitsCircle } from "./nodehq/static/map-overlays.js";
    const failures = [];
    for (const [mobile, counts] of [[false, [6, 9, 12, 16, 24]], [true, [6, 9, 16, 20]]]) {
      for (const count of counts) {
        const nodes = [{ id: "hub", is_hub: true, label: "Hub" }];
        for (let i = 0; i < count; i++) nodes.push({ id: "p" + i, label: "Peer " + i });
        const { placed, width, height } = layoutConstellation(nodes, mobile);
        const hub = placed[0];
        for (const target of placed.slice(1)) {
          const route = routeLink(hub, target, placed, { width, height });
          const obs = placed.filter(n => n !== hub && n !== target);
          for (const pt of route.points) {
            if (pt.x < 0 || pt.x > width || pt.y < 0 || pt.y > height) {
              failures.push({ kind: "bounds", mobile, count, target: target.id });
            }
          }
          for (let i = 0; i < route.points.length - 1; i++) {
            for (const o of obs) {
              if (segmentHitsCircle(route.points[i].x, route.points[i].y,
                  route.points[i + 1].x, route.points[i + 1].y, o, 4)) {
                failures.push({ kind: "crossing", mobile, count, target: target.id, obs: o.id });
              }
            }
          }
        }
      }
    }
    console.log(JSON.stringify(failures));
    """
    return json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", script], cwd=Path(__file__).parents[1], timeout=10
    ))


def test_queued_ping_skips_probe_when_removed_or_status_rtt_arrives(settings, monkeypatch):
    import threading

    hub = NodeHQV2Manager(settings)
    started = threading.Event()
    release = threading.Event()
    probed = []

    def controlled_ping(ip):
        probed.append(ip)
        if ip == "100.64.10.2":
            started.set()
            release.wait(timeout=3)
        return 14.0, "direct"

    monkeypatch.setattr(hub, "_ping_once", controlled_ping)
    hub._schedule_pings({
        "a": "100.64.10.2",
        "b": "100.64.10.3",
        "c": "100.64.10.4",
    })
    assert started.wait(timeout=3)
    # Remove "b" (departed/offline) and "c" (now covered by status RTT) before their probes run.
    hub._schedule_pings({"a": "100.64.10.2"})
    release.set()
    deadline = time.monotonic() + 3
    while hub._ping_running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not hub._ping_running
    assert probed == ["100.64.10.2"]
    assert set(hub._ping_targets) == {"a"}


def test_latency_timestamps_returned_and_expire_in_js_after_30s(client, monkeypatch, js_latency_expiry):
    raw = {
        "Self": {"ID": "self", "HostName": "local", "TailscaleIPs": ["100.64.10.1"]},
        "Peer": {
            "p": {"ID": "p", "HostName": "peer", "Online": True, "LatencyMs": 19.5, "TailscaleIPs": ["100.64.10.2"]},
        },
    }
    monkeypatch.setattr(fleet, "_local_config", lambda: {})
    monkeypatch.setattr(fleet, "read_status", lambda: raw)
    monkeypatch.setattr(overlays, "local_network", lambda: (None, None))
    hub = client.app.state.v2
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw)
    monkeypatch.setattr(hub, "_schedule_pings", lambda _: None)

    fleet_resp = client.get("/api/fleet").json()
    topo_resp = client.get("/api/fleet/topology").json()
    card = next(d for d in fleet_resp["devices"] if d["id"] == "p")
    node = next(n for n in topo_resp["nodes"] if n["id"] == "p")
    assert isinstance(card["latency_updated_at"], float)
    assert isinstance(node["latency_updated_at"], float)

    assert js_latency_expiry == {
        "at0": 19.5,
        "at25s": 19.5,
        "at26s": None,
        "labelFresh": "19.5 ms",
        "labelExpired": "",
        "nextEarliest": 25001,
        "nextAfterFirstExpires": 5000,
        "nextFutureSkew": 0,
        "nextNone": None,
        "resolveSecondDup": "nodekey:bbb",
        "resolveFirstDup": "nodekey:aaa",
        "resolveAmbiguousFallback": None,
        "resolveUniqueFallback": "unique-id",
    }


def test_high_latency_uses_blue_palette_and_readme_matches():
    root = Path(__file__).parents[1]
    css = (root / "nodehq/static/map-overlays.css").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    for forbidden in ("#b01139", "#fff5f7", "#ef8ea7"):
        assert forbidden not in css.lower()
    assert 'data-latency="high"' in css
    assert "#0b2d59" in css and "#d6e7fb" in css and "#0b4a99" in css
    assert "crimson" not in readme.lower()
    assert "deep navy blue is above 80 ms" in readme


def test_dense_constellation_connectors_avoid_occupied_circles(js_constellation_routing):
    assert js_constellation_routing == []
