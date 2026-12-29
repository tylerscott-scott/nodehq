from __future__ import annotations

import json
import math
import os
import re
import time
from typing import Any

from nodehq.devices import load_wol_allowlist, local_devices as _local_config
from nodehq.services import map_overlays
from nodehq.services.tailscale import read_status
from nodehq.services.windows_telemetry import get_windows_telemetry

DEVICE_DIR = "/static/devices/"
ICON_FILES = {
    "mac": "mac-studio.png",
    "windows": "windows-pc.png",
    "gaming": "gaming-pc.png",
    "linux": "mini-pc.png",
    "iphone": "iphone.png",
    "ipad": "ipad.png",
    "shared": "shared-device.svg",
    "ai": "ai-node.svg",
}
_SAFE_IMAGE = re.compile(r"^[A-Za-z0-9._-]+\.(png|svg|jpg|jpeg|webp)$")


# ---------------------------------------------------------------------------
# Optional local config (gitignored): devices.local.json
# ---------------------------------------------------------------------------

def _json_env(name: str) -> Any:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _normalize_aliases(config: dict[str, Any]) -> dict[str, str]:
    """Friendly display names keyed by hostname (case-insensitive)."""
    aliases: dict[str, str] = {}
    for source in (config.get("aliases"), _json_env("NODEHQ_ALIASES")):
        if isinstance(source, dict):
            aliases.update({str(k).strip().lower(): str(v).strip() for k, v in source.items() if str(v).strip()})
    return aliases


def _aliases() -> dict[str, str]:
    return _normalize_aliases(_local_config())


def _normalize_icons(config: dict[str, Any]) -> dict[str, str]:
    icons = config.get("icons")
    if not isinstance(icons, dict):
        return {}
    return {str(k).strip().lower(): str(v).strip() for k, v in icons.items() if str(v).strip()}


def _icons() -> dict[str, str]:
    return _normalize_icons(_local_config())


def _normalize_primary_markers(config: dict[str, Any]) -> tuple[str, ...]:
    markers = config.get("primary")
    if not isinstance(markers, list):
        return ()
    return tuple(str(m).strip().lower() for m in markers if str(m).strip())


def _primary_markers() -> tuple[str, ...]:
    return _normalize_primary_markers(_local_config())


def _normalize_lan_devices(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Optional non-Tailscale LAN devices to show as 'Not joined' until a matching host joins."""
    raw = config.get("lan_devices")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        dev_id = str(item.get("id") or "").strip()
        name = str(item.get("name") or dev_id).strip()
        if not dev_id or not name:
            continue
        match = item.get("match")
        matches = (
            [norm for m in match if (norm := str(m).strip().lower().rstrip("."))]
            if isinstance(match, list)
            else []
        )
        hostname = str(item.get("hostname") or "").strip()
        if hostname:
            norm_host = hostname.lower().rstrip(".")
            if norm_host and norm_host not in matches:
                matches.append(norm_host)
        elif not matches:
            matches.append(dev_id.lower())
        out.append({
            "id": dev_id,
            "name": name,
            "hostname": hostname,
            "match": matches,
            "subtitle": str(item.get("subtitle") or "Local LAN").strip(),
            "os": str(item.get("os") or "Local device").strip(),
            "lan_ip": str(item.get("lan_ip") or "").strip(),
            "mac": str(item.get("mac") or "").strip(),
            "icon": str(item.get("icon") or "gaming").strip(),
        })
    return out


def _lan_devices() -> list[dict[str, Any]]:
    return _normalize_lan_devices(_local_config())


def _icon_path(icon: str) -> str:
    if icon in ICON_FILES:
        return DEVICE_DIR + ICON_FILES[icon]
    if _SAFE_IMAGE.match(icon):
        return DEVICE_DIR + icon
    return DEVICE_DIR + ICON_FILES["linux"]


def _lookup(mapping: dict[str, str], *keys: str) -> str | None:
    for key in keys:
        if key and key.strip().lower() in mapping:
            return mapping[key.strip().lower()]
    return None


def friendly_peer_name(
    hostname: str, os_name: str, dns_name: str = "", *, aliases: dict[str, str] | None = None,
) -> str:
    """Display name for a tailnet peer: local alias first, then generic cleanup."""
    dns_short = (dns_name or "").split(".")[0]
    alias = _lookup(_aliases() if aliases is None else aliases, hostname, dns_name, dns_short)
    if alias:
        return alias
    low_host = (hostname or "").strip().lower()
    os_low = (os_name or "").lower()
    blob = low_host + " " + dns_short.strip().lower()
    # Tailscale names devices shared into your tailnet "device-of-shared-to-user".
    if "shared-to-user" in blob:
        return "Shared Device"
    if low_host in {"localhost", "localhost.localdomain", ""}:
        if "ipad" in os_low:
            return "iPad"
        if "ios" in os_low or "iphone" in os_low:
            return "iPhone"
        if "android" in os_low:
            return "Android"
    return hostname


def _tier_for(device: dict, *, primary_markers: tuple[str, ...] | None = None) -> str:
    blob = f"{device.get('id', '')} {device.get('name', '')} {device.get('hostname', '')} {device.get('os', '')}".lower()
    if device.get("is_self") or device.get("lan_device"):
        return "primary"
    if "shared-to-user" in blob or "shared device" in blob:
        return "other"
    markers = _primary_markers() if primary_markers is None else primary_markers
    if any(m in blob for m in markers):
        return "primary"
    os_low = str(device.get("os") or "").lower()
    if any(m in os_low for m in ("macos", "windows", "ios", "ipados")):
        return "primary"
    if any(m in blob for m in ("mac", "iphone", "ipad")):
        return "primary"
    return "other"


def assign_tiers(
    devices: list[dict], demo: bool = False, *, primary_markers: tuple[str, ...] | None = None,
) -> list[dict]:
    markers = () if demo else (_primary_markers() if primary_markers is None else primary_markers)
    for d in devices:
        d["tier"] = "primary" if demo else _tier_for(d, primary_markers=markers)
        if demo and d.get("tier_demo"):
            d["tier"] = d.pop("tier_demo")
        d.pop("tier_demo", None)
    devices.sort(key=lambda d: 0 if d.get("tier") == "primary" else 1)
    return devices


def wol_allowlist_ids(allowlist: tuple[tuple[str, str], ...] | None = None) -> set[str]:
    return set(load_wol_allowlist() if allowlist is None else dict(allowlist))


def _apply_live_wol(devices: list[dict[str, Any]], allowlist: tuple[tuple[str, str], ...] | None) -> None:
    allowed = wol_allowlist_ids(allowlist)
    for d in devices:
        candidates = [str(d.get("id") or ""), str(d.get("lan_id") or "")]
        match = next((c for c in candidates if c and c in allowed), None)
        d["wol_eligible"] = match is not None
        d["wol_id"] = match


def _allocate_placeholder_id(lan_id: str, used_ids: set[str]) -> str:
    if lan_id not in used_ids and lan_id.lower() not in used_ids:
        used_ids.add(lan_id)
        used_ids.add(lan_id.lower())
        return lan_id
    base = f"lan-{lan_id}"
    candidate = base
    suffix = 2
    while candidate in used_ids or candidate.lower() in used_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_ids.add(candidate)
    used_ids.add(candidate.lower())
    return candidate


def _lan_placeholder(lan: dict[str, Any], demo: bool = False, *, device_id: str | None = None) -> dict[str, Any]:
    return {
        "id": device_id or lan["id"],
        "lan_id": lan["id"],
        "name": lan["name"],
        "hostname": lan["hostname"] or None,
        "ip": None,
        "tailscale_ip": None,
        "lan_ip": None if demo else lan["lan_ip"] or None,
        "mac_address": (map_overlays.mask_mac_for_demo(lan["mac"]) if demo
                        else map_overlays.normalize_mac(lan["mac"])),
        "wifi_rssi_dbm": None,
        "role": lan["subtitle"],
        "os": lan["os"],
        "status": "not_joined",
        "status_label": "Not joined",
        "footer": "Ready to link on Tailscale",
        "image": _icon_path(lan["icon"]),
        "latency_ms": None,
        "latency_updated_at": None,
        "cpu_pct": None,
        "ram_used_gb": None,
        "ram_total_gb": None,
        "gpu_pct": None,
        "services": ["Local LAN"],
        "actions": ["files"],
        "is_self": False,
        "lan_device": True,
        "wol_eligible": False,
        "wol_id": None,
        "tier": "primary",
    }


DEMO_PEER_TRANSPORTS: dict[str, tuple[str, str | None]] = {
    "windows-pc": ("DIRECT", None),
    "iphone": ("DIRECT", None),
    "ipad": ("DIRECT", None),
    "mini-pc": ("DERP", "nyc"),
}


def transport_status_label(transport: str, relay: str | None) -> str:
    if transport == "DERP":
        return f"DERP {relay}" if relay else "DERP"
    if transport == "DIRECT":
        return "Direct"
    return ""


DEMO_LAN_DEVICE = {
    "id": "gaming-pc",
    "name": "Alienware PC",
    "hostname": "alienware-pc",
    "match": ["alienware-pc", "gaming-pc"],
    "subtitle": "Studio LAN",
    "os": "Windows 11 · Local",
    "lan_ip": "",
    "mac": "xx:xx:xx:xx:xx:47",
    "icon": "gaming",
}


def _demo_fleet(now: float | None = None) -> dict[str, Any]:
    t = now if now is not None else time.time()
    wave = math.sin(t / 7.0)
    wave2 = math.cos(t / 11.0)
    win_tel = get_windows_telemetry(demo=True)
    gen_tps = round(40.2 + 1.4 * wave, 1)
    ram_free = round(win_tel["memory_total_gb"] - win_tel["memory_used_gb"], 1) if (win_tel["memory_total_gb"] and win_tel["memory_used_gb"]) else 19.4

    data = {
        "mode": "demo",
        "tailnet": "example.tailnet.ts.net",
        "updated_at": round(t, 2),
        "summary": {
            "total": 6,
            "online": 4,
            "idle": 1,
            "offline": 0,
            "not_joined": 1,
        },
        "devices": [
            {
                "id": "workstation",
                "name": "Mac Studio",
                "hostname": "mac-studio.tailnet.ts.net",
                "ip": "100.64.x.10",
                "role": "Local Tailscale Host",
                "os": "macOS (arm64)",
                "status": "online",
                "status_label": "This Host",
                "footer": f"This host · Local AI {gen_tps} tok/s",
                "image": "/static/devices/mini-pc.png",
                "cpu_pct": round(34.0 + 6.0 * wave, 1),
                "ram_used_gb": round(16.0 + 1.1 * wave2, 1),
                "ram_total_gb": 32.0,
                "gpu_pct": round(78.0 + 7.5 * wave, 1),
                "services": ["llama-server :8080", "tmux (3)"],
                "actions": ["local-ai", "terminal", "files", "screen"],
                "is_self": True,
                "wol_eligible": False,
            },
            {
                "id": "windows-pc",
                "name": "Workstation PC",
                "hostname": "workstation-pc.tailnet.ts.net",
                "ip": "100.64.x.13",
                "role": "Tailnet Peer",
                "os": win_tel["os_version"] or "Windows 11 Pro",
                "status": win_tel["status"],
                "status_label": transport_status_label(*DEMO_PEER_TRANSPORTS["windows-pc"]),
                "footer": f'{transport_status_label(*DEMO_PEER_TRANSPORTS["windows-pc"])} · {ram_free} GB RAM free',
                "image": "/static/devices/mini-pc.png",
                "cpu_pct": win_tel["cpu_percent"],
                "ram_used_gb": win_tel["memory_used_gb"],
                "ram_total_gb": win_tel["memory_total_gb"],
                "disk_percent": win_tel["disk_percent"],
                "top_processes": win_tel["top_processes"][:3],
                "gpu_pct": None,
                "services": ["Windows Agent", "Docker", "SSH"],
                "actions": ["copy-ssh", "files", "screen"],
                "is_self": False,
                "wol_eligible": True,
            },
            {
                "id": "iphone",
                "name": "iPhone 17 Pro",
                "hostname": "iphone-17-pro.tailnet.ts.net",
                "ip": "100.64.x.14",
                "role": "Tailnet Peer",
                "os": "iOS",
                "status": "online",
                "status_label": transport_status_label(*DEMO_PEER_TRANSPORTS["iphone"]),
                "footer": transport_status_label(*DEMO_PEER_TRANSPORTS["iphone"]),
                "image": "/static/devices/iphone.png",
                "cpu_pct": None,
                "ram_used_gb": None,
                "ram_total_gb": None,
                "gpu_pct": None,
                "services": ["Tailscale Client"],
                "actions": ["local-ai"],
                "is_self": False,
                "wol_eligible": False,
            },
            {
                "id": "ipad",
                "name": "iPad",
                "hostname": "ipad.tailnet.ts.net",
                "ip": "100.64.x.22",
                "role": "iPadOS · Desk Display",
                "os": "iPadOS (arm64)",
                "status": "idle",
                "status_label": "Local",
                "footer": "Low-Power 60fps UI",
                "image": "/static/devices/ipad.png",
                "cpu_pct": None,
                "ram_used_gb": None,
                "ram_total_gb": None,
                "gpu_pct": None,
                "services": ["Tailscale Client"],
                "actions": ["local-ai"],
                "is_self": False,
                "wol_eligible": False,
                "tier_demo": "other",
            },
            {
                "id": "mini-pc",
                "name": "Linux Mini PC",
                "hostname": "mini-pc.tailnet.ts.net",
                "ip": "100.64.x.15",
                "role": "Linux · Build Server",
                "os": "Linux (x86_64)",
                "status": "online",
                "status_label": transport_status_label(*DEMO_PEER_TRANSPORTS["mini-pc"]),
                "footer": "Build server · Ready",
                "image": "/static/devices/mini-pc.png",
                "cpu_pct": round(12.0 + 3.0 * abs(wave2), 1),
                "ram_used_gb": 4.2,
                "ram_total_gb": 16.0,
                "gpu_pct": None,
                "services": ["SSH", "Playwright", "pytest"],
                "actions": ["copy-ssh", "files"],
                "is_self": False,
                "wol_eligible": False,
                "tier_demo": "other",
            },
            _lan_placeholder(DEMO_LAN_DEVICE, demo=True),
        ],
    }
    for device in data["devices"]:
        device["ip"] = map_overlays.mask_ip_for_demo(device["ip"])
        device["tailscale_ip"] = device["ip"]
        device["mac_address"] = map_overlays.mask_mac_for_demo(device.get("mac_address"))
        device["wifi_rssi_dbm"] = device["latency_ms"] = device["latency_updated_at"] = None
        if device["ip"] and device["id"] in {"workstation", "windows-pc", "iphone"}:
            device["footer"] = f'{device["ip"]} · {device["footer"]}'
    return data


def _pick_device_image(
    name: str, os_name: str, dns_name: str = "", *, icons: dict[str, str] | None = None,
) -> str:
    custom = _lookup(_icons() if icons is None else icons, name, dns_name, (dns_name or "").split(".")[0])
    if custom:
        return _icon_path(custom)
    low = f"{name} {dns_name} {os_name}".lower()
    if "shared-to-user" in low or "shared device" in low:
        return DEVICE_DIR + ICON_FILES["shared"]
    if "ipad" in low:
        return DEVICE_DIR + ICON_FILES["ipad"]
    if "iphone" in low or "ios" in low:
        return DEVICE_DIR + ICON_FILES["iphone"]
    if "gaming" in low:
        return DEVICE_DIR + ICON_FILES["gaming"]
    if "mac" in low or "darwin" in low:
        return DEVICE_DIR + ICON_FILES["mac"]
    if "windows" in low:
        return DEVICE_DIR + ICON_FILES["windows"]
    return DEVICE_DIR + ICON_FILES["linux"]


def peer_id(node: dict[str, Any], peer_key: str | None = None, *, is_self: bool = False) -> str:
    raw_id = str(node.get("ID") or "").strip()
    if raw_id:
        return raw_id.lower()
    if peer_key is not None and str(peer_key).strip():
        return str(peer_key).strip().lower()
    pub = str(node.get("PublicKey") or "").strip()
    if pub:
        return pub.lower()
    if is_self:
        return str(node.get("HostName") or (node.get("DNSName") or "").split(".")[0] or "self").strip().lower()
    dns_name = str(node.get("DNSName") or "").strip().rstrip(".")
    return (dns_name or str(node.get("HostName") or "").strip() or "unknown").lower()


def indexed_peers(raw_json: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return unique, stable (device_id, peer_node) pairs for Tailscale peers."""
    used: set[str] = set()
    self_node = raw_json.get("Self")
    if isinstance(self_node, dict):
        used.add(peer_id(self_node, is_self=True))
    peers = raw_json.get("Peer") or {}
    if not isinstance(peers, dict):
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for raw_key, peer in peers.items():
        if not isinstance(peer, dict):
            continue
        key_str = str(raw_key).strip()
        candidate = peer_id(peer, peer_key=key_str or None)
        if candidate in used:
            if key_str and key_str.lower() not in used:
                candidate = key_str.lower()
            else:
                suffix = 2
                while f"{candidate}-{suffix}" in used:
                    suffix += 1
                candidate = f"{candidate}-{suffix}"
        used.add(candidate)
        out.append((candidate, peer))
    return out


def peer_transport(node: dict[str, Any]) -> tuple[str, str | None]:
    """Classify the current route reported by tailscale status."""
    if str(node.get("CurAddr") or "").strip():
        return "DIRECT", None
    relay = str(node.get("Relay") or "").strip()
    return ("DERP", relay) if relay else ("UNKNOWN", None)


def _match_lan_devices(
    raw_nodes: list[tuple[str, dict[str, Any], bool]],
    lan_devices: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Unambiguously match LAN entries to Tailscale nodes, prioritizing exact configured FQDNs."""
    if not raw_nodes or not lan_devices:
        return {}
    node_fqdns: list[set[str]] = []
    node_shorts: list[set[str]] = []
    for _, node, _ in raw_nodes:
        dns_fqdn = str(node.get("DNSName") or "").strip().rstrip(".").lower()
        dns_short = dns_fqdn.split(".")[0] if dns_fqdn else ""
        host = str(node.get("HostName") or "").strip().rstrip(".").lower()
        node_fqdns.append({name for name in (dns_fqdn, host) if "." in name})
        node_shorts.append({name for name in (host, dns_short) if name})

    candidates: dict[int, list[tuple[bool, dict[str, Any]]]] = {}
    for lan in lan_devices:
        fqdn_patterns = {m for m in lan["match"] if "." in m}
        short_patterns = {m for m in lan["match"] if "." not in m}
        fqdn_hits = (
            [idx for idx, names in enumerate(node_fqdns) if names.intersection(fqdn_patterns)]
            if fqdn_patterns else []
        )
        if fqdn_hits:
            if len(fqdn_hits) == 1:
                candidates.setdefault(fqdn_hits[0], []).append((True, lan))
            continue
        if short_patterns:
            short_hits = [idx for idx, names in enumerate(node_shorts) if names.intersection(short_patterns)]
            if len(short_hits) == 1:
                candidates.setdefault(short_hits[0], []).append((False, lan))

    matched: dict[int, dict[str, Any]] = {}
    for idx, entries in candidates.items():
        fqdn_only = [lan for is_fqdn, lan in entries if is_fqdn]
        chosen = fqdn_only if fqdn_only else [lan for _, lan in entries]
        if len(chosen) == 1:
            matched[idx] = chosen[0]
    return matched


def parse_tailscale_status(
    raw_json: dict[str, Any], now: float | None = None, *, wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    """Convert tailscale status --json payload into normalized devices.

    Optional LAN devices from devices.local.json are auto-linked when a matching
    hostname joins Tailscale, and shown as "Not joined" until then.
    """
    t = now if now is not None else time.time()
    raw_config = _local_config()
    aliases = _normalize_aliases(raw_config)
    icons = _normalize_icons(raw_config)
    primary_markers = _normalize_primary_markers(raw_config)
    lan_devices = _normalize_lan_devices(raw_config)

    raw_nodes: list[tuple[str, dict[str, Any], bool]] = []
    self_node = raw_json.get("Self")
    if isinstance(self_node, dict):
        raw_nodes.append((peer_id(self_node, is_self=True), self_node, True))
    for dev_id, peer in indexed_peers(raw_json):
        raw_nodes.append((dev_id, peer, False))

    matched_lan = _match_lan_devices(raw_nodes, lan_devices)
    linked_lan = {lan["id"] for lan in matched_lan.values()}

    devices: list[dict[str, Any]] = []

    def _entry_to_device(dev_id: str, node: dict[str, Any], is_self: bool, lan: dict[str, Any] | None) -> dict[str, Any]:
        ip = map_overlays.tailnet_ipv4(node.get("TailscaleIPs"))
        tailscale_ip = map_overlays.tailnet_connect_ip(node.get("TailscaleIPs"))
        dns_name = (node.get("DNSName") or "").rstrip(".")
        host = node.get("HostName") or dns_name.split(".")[0] or "unknown"
        os_name = node.get("OS") or "unknown"
        online = bool(node.get("Online", is_self))
        active = bool(node.get("Active", online))
        status = "online" if online else ("idle" if active else "offline")
        transport, relay = peer_transport(node)

        display_name = lan["name"] if lan else friendly_peer_name(host, os_name, dns_name, aliases=aliases)
        if lan:
            alias = _lookup(aliases, host, dns_name, dns_name.split(".")[0])
            display_name = alias or lan["name"]
        role = lan["subtitle"] if lan else ("Local Tailscale Host" if is_self else "Tailnet Peer")
        status_label = "This host" if is_self else status.title()
        if not is_self and online and transport != "UNKNOWN":
            status_label = transport_status_label(transport, relay)
        actions = ["local-ai", "terminal", "files", "screen"] if is_self else ["copy-ssh"]
        image = _pick_device_image(host, os_name, dns_name, icons=icons)
        if lan and not _lookup(icons, host, dns_name, dns_name.split(".")[0]):
            image = _icon_path(lan["icon"])
        latency_ms = None if is_self else map_overlays.peer_latency_ms(node)
        display_ip = ip or tailscale_ip

        device = {
            "id": dev_id,
            "name": display_name,
            "hostname": dns_name or node.get("HostName") or None,
            "ip": ip,
            "tailscale_ip": tailscale_ip,
            "role": role,
            "os": os_name,
            "status": status,
            "status_label": status_label,
            "footer": f"{display_ip} · {status_label}" if display_ip else status_label,
            "image": image,
            "latency_ms": latency_ms,
            "latency_updated_at": round(t, 2) if latency_ms is not None else None,
            "mac_address": map_overlays.normalize_mac(lan["mac"]) if lan else None,
            "wifi_rssi_dbm": None,
            "cpu_pct": None,
            "ram_used_gb": None,
            "ram_total_gb": None,
            "gpu_pct": None,
            "services": ["Tailscale"] + (["NodeHQ"] if is_self else []),
            "actions": actions,
            "is_self": is_self,
            "wol_eligible": False,
        }
        if lan:
            device["lan_id"] = lan["id"]
            device["lan_device"] = True
        return device

    for idx, (dev_id, node, is_self) in enumerate(raw_nodes):
        devices.append(_entry_to_device(dev_id, node, is_self, matched_lan.get(idx)))

    used_ids: set[str] = set()
    for dev in devices:
        used_ids.add(dev["id"])
        used_ids.add(dev["id"].lower())
    for lan in lan_devices:
        if lan["id"] not in linked_lan:
            placeholder_id = _allocate_placeholder_id(lan["id"], used_ids)
            devices.append(_lan_placeholder(lan, demo=False, device_id=placeholder_id))

    _apply_live_wol(devices, wol_allowlist)
    assign_tiers(devices, demo=False, primary_markers=primary_markers)

    summary = {
        "total": len(devices),
        "online": sum(1 for d in devices if d["status"] == "online"),
        "idle": sum(1 for d in devices if d["status"] == "idle"),
        "offline": sum(1 for d in devices if d["status"] == "offline"),
        "not_joined": sum(1 for d in devices if d["status"] == "not_joined"),
    }
    magic_suffix = (raw_json.get("MagicDNSSuffix") or "").strip(".")
    peers = raw_json.get("Peer") or {}

    return {
        "mode": "live",
        "tailnet": magic_suffix or "local-tailnet",
        "notice": "" if peers else "No peers found. Check that your other devices have joined this tailnet.",
        "updated_at": round(t, 2),
        "summary": summary,
        "devices": devices,
    }


def add_host_network(devices: list[dict[str, Any]]) -> None:
    host = next((d for d in devices if d["is_self"]), None)
    if host:
        signal, mac = map_overlays.local_network()
        host["wifi_rssi_dbm"] = signal
        host["mac_address"] = host["mac_address"] or mac


def get_fleet_status(
    demo: bool = False, windows_hostname: str = "Windows PC", *, wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    if demo:
        data = _demo_fleet()
        assign_tiers(data["devices"], demo=True)
        return data

    status = read_status()
    if status is not None:
        data = parse_tailscale_status(status, wol_allowlist=wol_allowlist)
        add_host_network(data["devices"])
        return data

    # Live mode never falls back to simulated demo devices.
    raw_config = _local_config()
    lan_devices = _normalize_lan_devices(raw_config)
    primary_markers = _normalize_primary_markers(raw_config)
    used_ids: set[str] = set()
    devices = [
        _lan_placeholder(lan, demo=False, device_id=_allocate_placeholder_id(lan["id"], used_ids))
        for lan in lan_devices
    ]
    _apply_live_wol(devices, wol_allowlist)
    assign_tiers(devices, demo=False, primary_markers=primary_markers)
    return {
        "mode": "live",
        "tailnet": "unavailable",
        "updated_at": round(time.time(), 2),
        "notice": "Tailscale unavailable on this host — no live fleet data",
        "summary": {
            "total": len(devices),
            "online": 0,
            "idle": 0,
            "offline": 0,
            "not_joined": len(devices),
        },
        "devices": devices,
    }
