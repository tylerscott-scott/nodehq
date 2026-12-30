from __future__ import annotations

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
    assert ips["Mac Studio"] == "100.64.10.10"
    assert ips["Workstation PC"] == "100.64.10.13"
    assert ips["iPhone 17 Pro"] == "100.64.10.14"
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

    _write_devices(tmp_path, monkeypatch, {
        "WOL_ALLOWLIST_JSON": {"peer": "02:00:00:00:00:12"},
        "lan_devices": [{"id": "bad", "mac": "invalid"}],
    })
    monkeypatch.setenv("WOL_DEVICES_JSON", "{")
    settings = load_settings(tmp_path / "missing.env")
    assert "Invalid WOL_DEVICES_JSON" in caplog.text
    assert "Invalid devices.local.json lan_devices" in caplog.text
    cards = parse_tailscale_status({"Peer": {"peer": {"ID": "peer"}}}, wol_allowlist=settings.wol_allowlist)[0]["devices"]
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
    parsed = parse_tailscale_status(sample, wol_allowlist=settings.wol_allowlist)[0]["devices"]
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
