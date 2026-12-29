from __future__ import annotations

import json

from fastapi.testclient import TestClient

from nodehq.services.fleet import parse_tailscale_status


def _write_devices(tmp_path, monkeypatch, data: dict) -> None:
    path = tmp_path / "devices.local.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("NODEHQ_DEVICES_FILE", str(path))


LAN = {
    "lan_devices": [
        {
            "id": "gaming-pc",
            "name": "Gaming PC",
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
    lan = next(d for d in parsed["devices"] if d["name"] == "Gaming PC")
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
    matches = [d for d in linked["devices"] if d["name"] == "Gaming PC"]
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

    monkeypatch.setattr(fleet, "_local_config", fake_config)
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
    monkeypatch.setattr(fleet, "_local_config", lambda: {
        "lan_devices": [{"id": "ws", "hostname": "workstation", "mac": "02:00:00:00:00:47"}],
    })
    ambiguous = {d["id"]: d for d in parse_tailscale_status(raw, wol_allowlist=())["devices"]}
    assert ambiguous["p1"]["mac_address"] is None
    assert ambiguous["p2"]["mac_address"] is None

    monkeypatch.setattr(fleet, "_local_config", lambda: {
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
    assert by_id["nodekey:aaa"]["ip"] == "100.64.10.2"
    assert by_id["nodekey:bbb"]["ip"] == "100.64.10.3"
    assert by_id["nodekey:ccc"]["ip"] == "100.64.10.4"
    assert by_id["nodekey:ddd"]["ip"] == "100.64.10.5"

    hub = NodeHQV2Manager(settings)
    monkeypatch.setattr(hub, "_tailscale_status_json", lambda: raw)
    monkeypatch.setattr(hub, "_schedule_pings", lambda _: None)
    topo = hub.get_topology()
    node_ids = [n["id"] for n in topo["nodes"]]
    assert len(node_ids) == len(set(node_ids)) == 5
    assert {l["to"] for l in topo["links"]} == {"nodekey:aaa", "nodekey:bbb", "nodekey:ccc", "nodekey:ddd"}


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

    monkeypatch.setattr(fleet, "_local_config", lambda: {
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
    assert hub["id"] == "worker"
    assert placeholder["id"] != "worker"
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
    assert any(n["is_hub"] and n["id"] == "worker" for n in topo["nodes"])
    assert any(n["id"] == placeholder["id"] and not n["is_hub"] for n in topo["nodes"])
