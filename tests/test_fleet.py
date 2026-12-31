from __future__ import annotations
from inventory_fixture import mock_inventory

import json
import secrets
from unittest.mock import Mock

from fastapi.testclient import TestClient

from nodehq.services.fleet import parse_tailscale_status
from nodehq import devices
from nodehq.services import fleet, remote_helper


def _write_devices(tmp_path, monkeypatch, data: dict) -> None:
    path = tmp_path / "devices.local.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))


def _linux_fleet(count):
    return {"Peer": {str(i): {"ID": f"id-{i}", "HostName": f"box-{i}", "OS": "Linux"}
                     for i in range(count)}}


def test_one_config_snapshot_for_entire_fleet(client, tmp_path, monkeypatch):
    token = secrets.token_urlsafe(32)
    _write_devices(tmp_path, monkeypatch, {
        "aliases": {"box-0": "Build station"}, "icons": {"box-0": "ai"}, "primary": ["box-0"],
        "helpers": {"id-0": {"url": "http://127.0.0.1:8841", "token": token}},
    })
    monkeypatch.setattr(fleet, "read_status", lambda: _linux_fleet(15))
    metadata = Mock(wraps=devices.device_generation)
    read = Mock(wraps=devices.read_devices)
    monkeypatch.setattr(devices, "device_generation", metadata)
    monkeypatch.setattr(devices, "read_devices", read)
    monkeypatch.setattr(remote_helper, "read_devices", read)
    response = client.get("/api/fleet")
    assert token not in response.text
    cards = response.json()["devices"]
    assert len(cards) == 15 and cards[0]["name"] == "Build station"
    assert cards[0]["tier"] == "primary" and cards[0]["image"].endswith("ai-node.svg")
    assert cards[0]["helper"]["state"] == "pending"
    assert metadata.call_count == read.call_count == 1


def test_unreadable_config_warns_once_per_request(client, tmp_path, monkeypatch, caplog):
    _write_devices(tmp_path, monkeypatch, {"primary": ["box-0"]})
    monkeypatch.setattr(fleet, "read_status", lambda: _linux_fleet(31))
    read = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(devices, "read_devices", read)
    for attempt in (1, 2):
        response = client.get("/api/fleet").json()
        assert response["helpers_pending"] and len(response["devices"]) == 31
        warnings = [event for event in caplog.records if event.name == "nodehq.devices"]
        assert read.call_count == len(warnings) == attempt
    read.side_effect = None
    read.return_value = {"primary": ["box-0"]}
    recovered = client.get("/api/fleet").json()
    assert not recovered.get("helpers_pending") and recovered["devices"][0]["tier"] == "primary"
    assert read.call_count == 3


LAN = {
    "lan_devices": [
        {
            "id": "gaming-pc",
            "name": "Alienware PC",
            "hostname": "gaming-pc",
            "match": ["gaming"],
            "subtitle": "Gaming Tower · Home LAN",
            "icon": "gaming",
        }
    ]
}


def test_no_local_config_means_no_placeholder_devices(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(tmp_path / "missing.json"))
    sample = {
        "MagicDNSSuffix": "example.tailnet.ts.net",
        "Self": {"ID": "self-1", "HostName": "mac-studio", "TailscaleIPs": ["100.64.0.11"], "OS": "macOS", "Online": True},
        "Peer": {"p1": {"ID": "p1", "HostName": "windows-pc", "TailscaleIPs": ["100.64.0.12"], "OS": "windows", "Online": True}},
    }
    parsed = parse_tailscale_status(sample)
    assert len(parsed["devices"]) == 2
    assert parsed["summary"]["not_joined"] == 0


def test_configured_lan_device_shows_not_joined_then_auto_links(tmp_path, monkeypatch) -> None:
    _write_devices(tmp_path, monkeypatch, LAN)
    sample_without = {
        "MagicDNSSuffix": "example.tailnet.ts.net",
        "Self": {"ID": "self-1", "HostName": "mac-studio", "TailscaleIPs": ["100.64.0.11"], "OS": "macOS", "Online": True},
        "Peer": {"p1": {"ID": "p1", "HostName": "windows-pc", "TailscaleIPs": ["100.64.0.12"], "OS": "windows", "Online": True}},
    }
    parsed = parse_tailscale_status(sample_without)
    lan = next(d for d in parsed["devices"] if d["name"] == "Alienware PC")
    assert lan["status"] == "not_joined"
    assert lan["status_label"] == "Not joined"
    assert lan["image"].endswith("gaming-pc.png")

    # Once the LAN device joins Tailscale, it auto-links as online
    sample_with = {
        "MagicDNSSuffix": "example.tailnet.ts.net",
        "Self": {"ID": "self-1", "HostName": "mac-studio", "TailscaleIPs": ["100.64.0.11"], "OS": "macOS", "Online": True},
        "Peer": {"p2": {"ID": "p2", "HostName": "gaming-pc", "TailscaleIPs": ["100.64.0.33"], "OS": "windows", "Online": True}},
    }
    linked = parse_tailscale_status(sample_with)
    matches = [d for d in linked["devices"] if d["name"] == "Alienware PC"]
    assert len(matches) == 1
    assert matches[0]["status"] == "online"
    assert matches[0]["ip"] == "100.64.0.33"


def test_fleet_demo_endpoint_has_six_generic_hardware_cards(client: TestClient) -> None:
    res = client.get("/api/fleet?demo=1")
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "demo"
    assert data["summary"]["total"] == 6
    names = [d["name"] for d in data["devices"]]
    assert "Alienware PC" in names
    assert "Mac Studio" in names
    assert "Workstation PC" in names
    assert "iPhone 17 Pro" in names
    assert "Linux Mini PC" in names
    ips = {d["name"]: d["ip"] for d in data["devices"]}
    assert ips["Mac Studio"] == "100.64.x.10"
    assert ips["Workstation PC"] == "100.64.x.13"
    assert ips["iPhone 17 Pro"] == "100.64.x.14"
    assert all(not str(d["ip"]).startswith("100.64.0.") for d in data["devices"])


def test_demo_fleet_ignores_local_device_config(client: TestClient, tmp_path, monkeypatch) -> None:
    _write_devices(tmp_path, monkeypatch, {"lan_devices": [{"id": "gaming-pc", "name": "Office Tower"}]})
    fleet = client.get("/api/fleet?demo=1").json()
    lan = next(d for d in fleet["devices"] if d["id"] == "gaming-pc")
    assert lan["name"] == "Alienware PC"
    assert lan["hostname"] == "alienware-pc"
    assert lan["role"] == "Studio LAN"
    assert "Office Tower" not in str(fleet)
    topo = client.get("/api/fleet/topology?demo=1").json()
    node = next(n for n in topo["nodes"] if n["id"] == "gaming-pc")
    assert node["label"] == "Alienware PC"


def test_lan_device_mac_is_wake_on_lan_eligible(tmp_path, monkeypatch) -> None:
    cfg = dict(LAN)
    cfg["lan_devices"] = [dict(LAN["lan_devices"][0], mac="02:00:00:00:00:33")]
    _write_devices(tmp_path, monkeypatch, cfg)
    sample = {
        "Self": {"ID": "self-1", "HostName": "mac-studio", "TailscaleIPs": ["100.64.0.11"], "OS": "macOS", "Online": True},
        "Peer": {},
    }
    lan = next(d for d in parse_tailscale_status(sample)["devices"] if d["id"] == "gaming-pc")
    assert lan["wol_eligible"] is True
    assert lan["wol_id"] == "gaming-pc"


def test_cards_and_topology_use_the_current_direct_address(settings, monkeypatch):
    from nodehq.services.v2_hub import NodeHQV2Manager

    raw = {
        "Self": {"ID": "self", "HostName": "server"},
        "Peer": {"p": {"ID": "peer", "HostName": "peer", "Online": True, "Relay": "ord",
                       "CurAddr": "192.0.2.2:1", "TailscaleIPs": ["100.64.0.2"]}},
    }
    cards = parse_tailscale_status(raw)["devices"]
    assert next(card for card in cards if card["id"] == "peer")["status_label"] == "Direct"
    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr("nodehq.services.map_overlays.local_network", lambda: (None, None))
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw)
    monkeypatch.setattr(hub, "_schedule_pings", lambda targets: None)
    link, = hub.get_topology()["links"]
    assert (link["transport"], link["relay"]) == ("DIRECT", None)


def test_failed_ping_clears_last_success(settings, monkeypatch):
    import threading
    from nodehq.services.v2_hub import NodeHQV2Manager

    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(threading.Thread, "start", lambda thread: thread.run())
    monkeypatch.setattr(hub, "_ping_once", lambda _: (12.0, "direct"))
    targets = {"peer": "192.0.2.2"}
    hub._schedule_pings(targets)
    assert list(hub._ping_hist["peer"]) == [12.0]
    hub._ping_last.clear()
    monkeypatch.setattr(hub, "_ping_once", lambda _: (None, None))
    hub._schedule_pings(targets)
    assert not hub._ping_hist.get("peer")
    assert "peer" in hub._ping_last


def test_wol_ui_and_dispatch_share_validated_targets(tmp_path, monkeypatch, caplog):
    from nodehq.config import load_settings
    from nodehq.services.v2_hub import NodeHQV2Manager

    for key in ("NODEHQ_DEMO", "DEMO", "NODEHQ_HOSTED_DEMO", "WOL_ALLOWLIST_JSON"):
        monkeypatch.delenv(key, raising=False)
    _write_devices(tmp_path, monkeypatch, {
        "WOL_ALLOWLIST_JSON": {"peer": "02:00:00:00:00:12"},
        "lan_devices": [{"id": "bad", "mac": "invalid"}],
    })
    monkeypatch.setenv("WOL_DEVICES_JSON", "{")
    settings = load_settings(tmp_path / "missing.env")
    assert "Invalid WOL_DEVICES_JSON" in caplog.text
    assert "Invalid devices.local.json lan_devices" in caplog.text
    cards = parse_tailscale_status({"Peer": {"peer": {"ID": "peer"}}}, wol_allowlist=settings.wol_allowlist)["devices"]
    ids = {card["wol_id"] for card in cards if card["wol_eligible"]}
    assert ids == {"peer"}
    monkeypatch.setattr("nodehq.services.v2_services._default_udp_sender", lambda *_: None)
    assert NodeHQV2Manager(settings).wake_device("peer")["ok"]
    path = tmp_path / "devices.local.json"
    path.write_text("{", encoding="utf-8")
    assert load_settings(tmp_path / "missing.env").wol_allowlist == ()
    assert "Invalid devices.local.json configuration" in caplog.text


def test_demo_host_and_card_share_one_sample():
    from nodehq.services.fleet import _demo_fleet

    loads = set()
    for now in (0, 10, 30):
        fleet = _demo_fleet(now=now)
        host = next(device for device in fleet["devices"] if device.get("is_self"))
        hw = fleet["hardware"]
        assert host["cpu_pct"] == hw["cpu_load_pct"]
        assert host["gpu_pct"] == hw["gpu_load_pct"]
        assert host["ram_used_gb"] == hw["unified_mem_used_gb"]
        loads.add(host["cpu_pct"])
    assert len(loads) > 1
def test_case_sensitive_lan_placeholder_wol_id_preserved(tmp_path, monkeypatch) -> None:
    from nodehq.config import load_settings
    from nodehq.services.fleet import get_fleet_status
    from nodehq.services.v2_hub import NodeHQV2Manager

    # Mixed-case LAN placeholder keeps its original WoL ID even when a separate lowercase
    # allowlist entry exists.
    _write_devices(tmp_path, monkeypatch, {
        "lan_devices": [
            {
                "id": "Studio",
                "name": "Studio PC",
                "hostname": "studio-pc",
                "mac": "02:00:00:00:00:11",
            }
        ],
        "WOL_ALLOWLIST_JSON": {"studio": "02:00:00:00:00:22"},
    })
    settings = load_settings(tmp_path / "missing.env")
    sample = {
        "Self": {"ID": "self-1", "HostName": "mac-studio", "TailscaleIPs": ["100.64.0.11"], "OS": "macOS", "Online": True},
        "Peer": {},
    }
    parsed = parse_tailscale_status(sample, wol_allowlist=settings.wol_allowlist)["devices"]
    lan = next(d for d in parsed if d["name"] == "Studio PC")
    assert lan["wol_eligible"] is True
    assert lan["wol_id"] == "Studio"

    # Tailscale-unavailable fallback also preserves the original LAN WoL ID.
    monkeypatch.setattr("nodehq.services.fleet.read_status", lambda: None)
    offline = get_fleet_status(wol_allowlist=settings.wol_allowlist)[0]["devices"]
    assert offline[0]["wol_eligible"] is True
    assert offline[0]["wol_id"] == "Studio"

    # Dispatching with wol_id sends the magic packet for "Studio" (02:...:11), not "studio" (02:...:22).
    sent: list[bytes] = []
    monkeypatch.setattr("nodehq.services.v2_services._default_udp_sender", lambda packet, _addr: sent.append(packet))
    res = NodeHQV2Manager(settings).wake_device(lan["wol_id"])
    assert res["ok"] is True
    assert sent and sent[0].endswith(bytes.fromhex("020000000011") * 16)

    # Without its own MAC, "Studio" must NOT match the separate lowercase "studio" allowlist entry.
    _write_devices(tmp_path, monkeypatch, {
        "lan_devices": [{"id": "Studio", "name": "Studio PC", "hostname": "studio-pc"}],
        "WOL_ALLOWLIST_JSON": {"studio": "02:00:00:00:00:22"},
    })
    settings_no_mac = load_settings(tmp_path / "missing.env")
    parsed_no_mac = parse_tailscale_status(sample, wol_allowlist=settings_no_mac.wol_allowlist)["devices"]
    lan_no_mac = next(d for d in parsed_no_mac if d["name"] == "Studio PC")
    assert lan_no_mac["wol_eligible"] is False
    assert lan_no_mac["wol_id"] is None
def test_parse_tailscale_status_loads_local_config_once_for_large_fleet(monkeypatch) -> None:
    from nodehq.services import fleet

    calls = 0

    def fake_config():
        nonlocal calls
        calls += 1
        return {
            "aliases": {"peer-1": "Peer One"},
            "icons": {"peer-2": "ai"},
            "primary": ["peer-3"],
            "lan_devices": [],
        }

    mock_inventory(monkeypatch, fake_config)
    raw = {
        "Self": {"ID": "self-1", "HostName": "host", "TailscaleIPs": ["100.64.10.1"], "OS": "macOS", "Online": True},
        "Peer": {
            f"nodekey:p{i}": {
                "ID": f"p{i}",
                "HostName": f"peer-{i}",
                "TailscaleIPs": [f"100.64.10.{i + 1}"],
                "OS": "linux",
                "Online": True,
            }
            for i in range(1, 65)
        },
    }
    parsed = parse_tailscale_status(raw, wol_allowlist=())
    assert len(parsed["devices"]) == 65
    assert calls == 1


def test_ipv6_only_peer_preserves_connect_address_with_nullable_ipv4(monkeypatch, settings) -> None:
    from nodehq.services.v2_hub import NodeHQV2Manager

    monkeypatch.setattr("nodehq.services.fleet._local_config", lambda: {})
    monkeypatch.setattr("nodehq.services.map_overlays.local_network", lambda: (None, None))
    raw = {
        "Self": {"ID": "self", "HostName": "host", "TailscaleIPs": ["100.64.10.1"], "Online": True},
        "Peer": {
            "v6": {"ID": "v6", "HostName": "ipv6-box", "TailscaleIPs": ["fe80::1", "::1", "fd00::2"], "OS": "linux", "Online": True},
            "badv6": {"ID": "badv6", "HostName": "bad-box", "TailscaleIPs": ["fe80::1%eth0", "ff02::1", "::"], "OS": "linux", "Online": True},
        },
    }
    cards = {d["id"]: d for d in parse_tailscale_status(raw, wol_allowlist=())["devices"]}
    assert cards["v6"]["ip"] is None
    assert cards["v6"]["tailscale_ip"] == "fd00::2"
    assert cards["badv6"]["ip"] is None
    assert cards["badv6"]["tailscale_ip"] is None

    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw)
    scheduled = {}
    monkeypatch.setattr(hub, "_schedule_pings", scheduled.update)
    hub.get_topology()
    assert scheduled == {"v6": "fd00::2"}


def test_ambiguous_hostname_does_not_assign_lan_mac_and_prefers_exact_fqdn(monkeypatch) -> None:
    from nodehq.services import fleet

    raw = {
        "Self": {"ID": "self", "HostName": "host", "TailscaleIPs": ["100.64.10.1"], "Online": True},
        "Peer": {
            "p1": {
                "ID": "p1",
                "HostName": "workstation",
                "DNSName": "workstation.example.test.",
                "TailscaleIPs": ["100.64.10.2"],
                "Online": True,
            },
            "p2": {
                "ID": "p2",
                "HostName": "workstation",
                "DNSName": "workstation-1.example.test.",
                "TailscaleIPs": ["100.64.10.3"],
                "Online": True,
            },
        },
    }
    mock_inventory(monkeypatch, {
        "lan_devices": [{"id": "ws", "hostname": "workstation", "mac": "02:00:00:00:00:47"}],
    })
    ambiguous = {d["id"]: d for d in parse_tailscale_status(raw, wol_allowlist=())["devices"]}
    assert ambiguous["p1"]["mac_address"] is None
    assert ambiguous["p2"]["mac_address"] is None

    mock_inventory(monkeypatch, {
        "lan_devices": [{
            "id": "ws",
            "hostname": "workstation",
            "match": ["workstation.example.test", "workstation"],
            "mac": "02:00:00:00:00:47",
        }],
    })
    resolved = {d["id"]: d for d in parse_tailscale_status(raw, wol_allowlist=())["devices"]}
    assert resolved["p1"]["mac_address"] == "02:00:00:00:00:47"
    assert resolved["p2"]["mac_address"] is None


def test_missing_peer_ids_use_unique_stable_keys_for_duplicate_hostnames(monkeypatch, settings) -> None:
    from nodehq.services.v2_hub import NodeHQV2Manager

    monkeypatch.setattr("nodehq.services.fleet._local_config", lambda: {})
    monkeypatch.setattr("nodehq.services.map_overlays.local_network", lambda: (None, None))
    raw = {
        "Self": {"ID": "self", "HostName": "host", "TailscaleIPs": ["100.64.10.1"], "Online": True},
        "Peer": {
            "nodekey:aaa": {"HostName": "worker", "DNSName": "worker-a.example.test.", "TailscaleIPs": ["100.64.10.2"], "Online": True},
            "nodekey:bbb": {"HostName": "worker", "DNSName": "worker-b.example.test.", "TailscaleIPs": ["100.64.10.3"], "Online": True},
            "nodekey:ccc": {"TailscaleIPs": ["100.64.10.4"], "Online": True},
            "nodekey:ddd": {"TailscaleIPs": ["100.64.10.5"], "Online": True},
        },
    }
    parsed = parse_tailscale_status(raw, wol_allowlist=())
    ids = [d["id"] for d in parsed["devices"]]
    assert len(ids) == len(set(ids)) == 5
    by_id = {d["id"]: d for d in parsed["devices"]}
    assert all(not key.startswith("nodekey:") for key in by_id)
    shuffled = {**raw, "Peer": dict(reversed(list(raw["Peer"].items())))}
    again = parse_tailscale_status(shuffled, wol_allowlist=())["devices"]
    assert {d["ip"]: d["id"] for d in again} == {d["ip"]: d["id"] for d in by_id.values()}
    assert {device["ip"] for key, device in by_id.items() if key != "self"} == {
        "100.64.10.2", "100.64.10.3", "100.64.10.4", "100.64.10.5",
    }

    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw)
    monkeypatch.setattr(hub, "_schedule_pings", lambda _: None)
    topo = hub.get_topology()
    node_ids = [n["id"] for n in topo["nodes"]]
    assert len(node_ids) == len(set(node_ids)) == 5
    assert {l["to"] for l in topo["links"]} == set(by_id) - {"self"}


def test_demo_mini_pc_transport_is_consistent_between_fleet_and_topology(client: TestClient) -> None:
    fleet_data = client.get("/api/fleet?demo=1").json()
    topo_data = client.get("/api/fleet/topology?demo=1").json()
    mini_card = next(d for d in fleet_data["devices"] if d["id"] == "mini-pc")
    mini_node = next(n for n in topo_data["nodes"] if n["id"] == "mini-pc")
    mini_link = next(l for l in topo_data["links"] if l["to"] == "mini-pc")
    assert mini_link["transport"] == "DERP"
    assert mini_link["relay"] == "nyc"
    assert mini_card["status_label"] == "DERP nyc"
    assert mini_node["sub"] == "Linux Build Server"


def test_unmatched_lan_placeholder_allocates_unique_id_and_keeps_wol_id(monkeypatch, settings) -> None:
    from dataclasses import replace
    from nodehq.services import fleet
    from nodehq.services.v2_hub import NodeHQV2Manager

    mock_inventory(monkeypatch, {
        "lan_devices": [{"id": "worker", "name": "LAN Worker", "hostname": "worker", "mac": "02:00:00:00:00:47"}],
    })
    monkeypatch.setattr("nodehq.services.map_overlays.local_network", lambda: (None, None))
    raw = {
        "Self": {"HostName": "worker", "TailscaleIPs": ["100.64.10.1"], "OS": "macOS", "Online": True},
        "Peer": {
            "p2": {"ID": "p2", "HostName": "worker", "TailscaleIPs": ["100.64.10.2"], "OS": "linux", "Online": True},
        },
    }
    allowlist = (("worker", "02:00:00:00:00:47"),)
    parsed = parse_tailscale_status(raw, wol_allowlist=allowlist)
    devices = parsed["devices"]
    ids = [d["id"] for d in devices]
    assert len(ids) == len(set(ids)) == 3
    hub = next(d for d in devices if d["is_self"])
    placeholder = next(d for d in devices if d["status"] == "not_joined")
    assert hub["id"] != "worker"
    assert placeholder["id"] == "worker"
    assert placeholder["lan_id"] == "worker"
    assert placeholder["wol_eligible"] is True
    assert placeholder["wol_id"] == "worker"

    cfg = replace(settings, wol_allowlist=allowlist)
    hub_mgr = NodeHQV2Manager(cfg)
    monkeypatch.setattr(hub_mgr, "_tailscale_status_json", lambda: raw)
    monkeypatch.setattr(hub_mgr, "_schedule_pings", lambda _: None)
    topo = hub_mgr.get_topology()
    node_ids = [n["id"] for n in topo["nodes"]]
    assert len(node_ids) == len(set(node_ids)) == 3
    assert any(n["is_hub"] and n["id"] == hub["id"] for n in topo["nodes"])
    assert any(n["id"] == placeholder["id"] and not n["is_hub"] for n in topo["nodes"])
