from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from nodehq.devices import DeviceSnapshot, device_inventory, load_wol_allowlist, local_devices as _local_config
from nodehq.helper.updates import tailscale_info
from nodehq.services.metrics_history import demo_usage, valid_id
from nodehq.services.tailscale import read_fleet_status as read_status
from nodehq.services.device_times import device_times, tailscale_time, warning_days
from nodehq.services.telemetry import demo_hardware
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


def _aliases(config: dict[str, Any]) -> dict[str, str]:
    """Friendly display names keyed by hostname (case-insensitive)."""
    aliases: dict[str, str] = {}
    for source in (config.get("aliases"), _json_env("NODEHQ_ALIASES")):
        if isinstance(source, dict):
            aliases.update({str(k).strip().lower(): str(v).strip() for k, v in source.items() if str(v).strip()})
    return aliases


def _icons(config: dict[str, Any]) -> dict[str, str]:
    icons = config.get("icons")
    if not isinstance(icons, dict):
        return {}
    return {str(k).strip().lower(): str(v).strip() for k, v in icons.items() if str(v).strip()}


def _primary_markers(config: dict[str, Any]) -> tuple[str, ...]:
    markers = config.get("primary")
    if not isinstance(markers, list):
        return ()
    return tuple(str(m).strip().lower() for m in markers if str(m).strip())


def _lan_devices(config: dict[str, Any]) -> list[dict[str, Any]]:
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
        matches = [str(m).strip().lower() for m in match if str(m).strip()] if isinstance(match, list) else []
        hostname = str(item.get("hostname") or dev_id).strip()
        if not matches:
            matches = [hostname.lower()]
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


def friendly_peer_name(hostname: str, os_name: str, dns_name: str = "") -> str:
    """Display name for a tailnet peer: local alias first, then generic cleanup."""
    alias = _lookup(_aliases(_local_config()), hostname, dns_name, (dns_name or "").split(".")[0])
    return alias or _default_peer_name(hostname, os_name, dns_name)


def _default_peer_name(hostname: str, os_name: str, dns_name: str) -> str:
    dns_short = (dns_name or "").split(".")[0]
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


def _tier_for(device: dict, primary: tuple[str, ...]) -> str:
    blob = f"{device.get('id', '')} {device.get('name', '')} {device.get('hostname', '')} {device.get('os', '')}".lower()
    if device.get("is_self") or device.get("lan_device"):
        return "primary"
    if "shared-to-user" in blob or "shared device" in blob:
        return "other"
    if any(m in blob for m in primary):
        return "primary"
    os_low = str(device.get("os") or "").lower()
    if any(m in os_low for m in ("macos", "windows", "ios", "ipados")):
        return "primary"
    if any(m in blob for m in ("mac", "iphone", "ipad")):
        return "primary"
    return "other"


def assign_tiers(devices: list[dict], demo: bool = False, *, primary: tuple[str, ...] = ()) -> list[dict]:
    for d in devices:
        d["tier"] = "primary" if demo else _tier_for(d, primary)
        if demo and d.get("tier_demo"):
            d["tier"] = d.pop("tier_demo")
        d.pop("tier_demo", None)
    devices.sort(key=lambda d: 0 if d.get("tier") == "primary" else 1)
    return devices


def _apply_live_wol(devices: list[dict[str, Any]], allowlist: tuple[tuple[str, str], ...] | None,
                    config: dict[str, Any]) -> None:
    allowed = load_wol_allowlist(config) if allowlist is None else dict(allowlist)
    for d in devices:
        candidates = [str(d.get("id") or ""), str(d.get("lan_id") or "")]
        match = next((c for c in candidates if c and c in allowed), None)
        d["wol_eligible"] = match is not None
        d["wol_id"] = match


def _lan_placeholder(lan: dict[str, Any], now: datetime, demo: bool = False) -> dict[str, Any]:
    return {
        "id": lan["id"],
        "history_available": valid_id(lan["id"]),
        "name": lan["name"],
        "hostname": lan["hostname"],
        "ip": "—" if demo or not lan["lan_ip"] else lan["lan_ip"],
        "role": lan["subtitle"],
        "os": lan["os"],
        "status": "not_joined",
        "status_label": "Not joined",
        **device_times(now),
        "footer": "Ready to link on Tailscale",
        "image": _icon_path(lan["icon"]),
        "latency_ms": None,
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


DEMO_LAN_DEVICE = {
    "id": "gaming-pc",
    "name": "Alienware PC",
    "hostname": "alienware-pc",
    "match": ["alienware-pc", "gaming-pc"],
    "subtitle": "Studio LAN",
    "os": "Windows 11 · Local",
    "lan_ip": "",
    "mac": "",
    "icon": "gaming",
}


def _demo_fleet(now: float | None = None, windows_hostname: str = "Windows PC") -> dict[str, Any]:
    t = now if now is not None else time.time()
    snapshot = datetime.fromtimestamp(t, UTC)
    wave = math.sin(t / 7.0)
    wave2 = math.cos(t / 11.0)
    win_tel = get_windows_telemetry(demo=True)
    gen_tps = round(40.2 + 1.4 * wave, 1)
    # The sample meters and the final point on each chart share one source.
    hardware = demo_hardware(t)
    windows_cpu, windows_ram = demo_usage("windows-pc")
    mini_cpu, mini_ram = demo_usage("mini-pc")
    ram_used = 32 * windows_ram / 100
    ram_free = round(32 - ram_used, 1)

    return {
        "mode": "demo",
        "hardware": hardware,
        "tailnet": "example.tailnet.ts.net",
        "updated_at": snapshot.timestamp(),
        "summary": {
            "total": 6,
            "online": 3,
            "idle": 1,
            "offline": 1,
            "not_joined": 1,
        },
        "devices": [
            {
                "id": "workstation",
                "name": "Mac Studio",
                "hostname": "mac-studio.tailnet.ts.net",
                "ip": "100.64.10.10",
                "role": "Local Tailscale Host",
                "os": "macOS (arm64)",
                "status": "online",
                "status_label": "This Host",
                **device_times(snapshot),
                "footer": f"100.64.10.10 · This host · Local AI {gen_tps} tok/s",
                "image": "/static/devices/mini-pc.png",
                "latency_ms": round(1.2 + 0.3 * abs(wave), 1),
                "cpu_pct": hardware["cpu_load_pct"],
                "ram_used_gb": hardware["unified_mem_used_gb"],
                "ram_total_gb": hardware["unified_mem_total_gb"],
                "gpu_pct": hardware["gpu_load_pct"],
                "services": ["llama-server :8080", "tmux (3)"],
                "actions": ["local-ai", "terminal", "files", "screen"],
                "is_self": True,
                "wol_eligible": False,
            },
            {
                "id": "windows-pc",
                "name": "Workstation PC",
                "hostname": "workstation-pc.tailnet.ts.net",
                "ip": "100.64.10.13",
                "role": "Tailnet Peer",
                "os": win_tel["os_version"] or "Windows 11 Pro",
                "status": win_tel["status"],
                "status_label": "Direct",
                **device_times(snapshot, expiry=snapshot + timedelta(days=4)),
                "footer": f"100.64.10.13 · Direct · {ram_free} GB RAM free",
                "image": "/static/devices/mini-pc.png",
                "latency_ms": round(2.6 + 0.5 * abs(wave2), 1),
                "cpu_pct": windows_cpu,
                "ram_used_gb": ram_used,
                "ram_total_gb": win_tel["memory_total_gb"],
                "disk_percent": win_tel["disk_percent"],
                "helper": {
                    "state": "simulated",
                    "cpu_pct": windows_cpu,
                    "ram": {"used": round(ram_used * 2**30), "total": 32 * 2**30},
                    "gpu_pct": round(34 + 7 * wave, 1),
                    "gpu_temp_c": 62, "cpu_temp_c": 54, "system_temp_c": 38,
                    "vram_used_mb": 3584, "vram_total_mb": 8192, "gpu_memory_type": "dedicated",
                    "smart_status": "warning", "smart_warnings": ["Disk 2 warning"],
                    "disk": {"used": round(581.6 * 2**30), "total": 1000 * 2**30},
                },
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
                "ip": "100.64.10.14",
                "role": "Tailnet Peer",
                "os": "iOS",
                "status": "offline",
                "status_label": "Offline",
                **device_times(snapshot, seen=snapshot - timedelta(minutes=14)),
                "footer": "100.64.10.14",
                "image": "/static/devices/iphone.png",
                "latency_ms": None,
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
                "ip": "100.64.10.22",
                "role": "iPadOS · Desk Display",
                "os": "iPadOS (arm64)",
                "status": "idle",
                "status_label": "Local",
                **device_times(snapshot),
                "footer": "Low-Power 60fps UI",
                "image": "/static/devices/ipad.png",
                "latency_ms": round(24.5 + 1.8 * abs(wave2), 1),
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
                "ip": "100.64.10.15",
                "role": "Linux · Build Server",
                "os": "Linux (x86_64)",
                "status": "online",
                "status_label": "Direct",
                **device_times(snapshot),
                "footer": "Build server · Ready",
                "image": "/static/devices/mini-pc.png",
                "latency_ms": round(14.1 + 1.2 * abs(wave), 1),
                "cpu_pct": mini_cpu,
                "ram_used_gb": 16 * mini_ram / 100,
                "ram_total_gb": 16.0,
                "gpu_pct": None,
                "services": ["SSH", "Playwright", "pytest"],
                "actions": ["copy-ssh", "files"],
                "is_self": False,
                "wol_eligible": False,
                "tier_demo": "other",
            },
            _lan_placeholder(DEMO_LAN_DEVICE, snapshot, demo=True),
        ],
    }


def _pick_device_image(name: str, os_name: str, dns_name: str = "") -> str:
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


def peer_transport(node: dict[str, Any]) -> tuple[str, str | None]:
    """Classify the current route reported by tailscale status."""
    if str(node.get("CurAddr") or "").strip():
        return "DIRECT", None
    relay = str(node.get("Relay") or "").strip()
    return ("DERP", relay) if relay else ("UNKNOWN", None)


def parse_tailscale_status(
    raw_json: dict[str, Any], now: float | None = None, *, wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    """Convert tailscale status --json payload into normalized devices.

    Optional LAN devices from devices.local.json are auto-linked when a matching
    hostname joins Tailscale, and shown as "Not joined" until then.
    """
    return _parse_status(raw_json, device_inventory(), now, wol_allowlist)


def _parse_status(raw_json: dict[str, Any], inventory: DeviceSnapshot | None, now: float | None,
                  wol_allowlist: tuple[tuple[str, str], ...] | None) -> dict[str, Any]:
    t = now if now is not None else time.time()
    snapshot = datetime.fromtimestamp(t, UTC)
    warn_days = warning_days()
    devices: list[dict[str, Any]] = []
    config = inventory.config if inventory else {}
    aliases = _aliases(config)
    icons = _icons(config)
    lan_devices = _lan_devices(config)
    linked_lan: set[str] = set()

    def _entry_to_device(node: dict[str, Any], is_self: bool) -> dict[str, Any]:
        ips = node.get("TailscaleIPs") or []
        ip = ips[0] if ips else "—"
        dns_name = (node.get("DNSName") or "").rstrip(".")
        host = node.get("HostName") or dns_name.split(".")[0] or "unknown"
        os_name = node.get("OS") or "unknown"
        online = bool(node.get("Online", is_self))
        # Active describes recent traffic, even for a peer that went offline.
        status = "online" if online else "offline"
        transport, relay = peer_transport(node)

        hostnames = {str(host).lower(), dns_name.lower(), dns_name.split(".")[0].lower()}
        lan = next((lan for lan in lan_devices if hostnames.intersection([lan["hostname"].lower(), *lan["match"]])), None)
        if lan:
            linked_lan.add(lan["id"])

        keys = host, dns_name, dns_name.split(".")[0]
        display_name = _lookup(aliases, *keys) or (lan["name"] if lan else _default_peer_name(host, os_name, dns_name))
        role = lan["subtitle"] if lan else ("Local Tailscale Host" if is_self else "Tailnet Peer")
        status_label = "This host" if is_self and status != "offline" else status.title()
        if not is_self and online and transport != "UNKNOWN":
            status_label = f"DERP {relay}" if relay else "Direct"
        actions = ["local-ai", "terminal", "files", "screen"] if is_self else ["copy-ssh"]
        icon = _lookup(icons, *keys) or (lan["icon"] if lan else None)
        image = _icon_path(icon) if icon else _pick_device_image(host, os_name, dns_name)

        device = {
            "id": str(node.get("ID") or host).lower(),
            "name": display_name,
            "hostname": dns_name or host,
            "ip": ip,
            "role": role,
            "os": os_name,
            "tailscale": tailscale_info(node, raw_json if is_self else None),
            "status": status,
            "status_label": status_label,
            **device_times(
                snapshot, expiry=tailscale_time(node.get("KeyExpiry")),
                expired=node.get("Expired") is True,
                seen=tailscale_time(node.get("LastSeen")), warn_days=warn_days,
            ),
            "footer": f"{ip} · {status_label}",
            "image": image,
            "latency_ms": None,
            "cpu_pct": None,
            "ram_used_gb": None,
            "ram_total_gb": None,
            "gpu_pct": None,
            "services": ["Tailscale"] + (["NodeHQ"] if is_self else []),
            "actions": actions,
            "is_self": is_self,
            "wol_eligible": False,
        }
        # Keep cards usable without a stable ID, but never associate history
        # with a display name or an ID that the history route cannot accept.
        if not valid_id(node.get("ID")):
            device["history_available"] = False
        else:
            # Card URLs are lowercase. Ownership is case-sensitive.
            device["_stable_id"] = node["ID"]
        if lan:
            device["lan_id"] = lan["id"]
            device["lan_device"] = True
        return device

    self_node = raw_json.get("Self")
    if isinstance(self_node, dict):
        devices.append(_entry_to_device(self_node, is_self=True))

    peers = raw_json.get("Peer") or {}
    if isinstance(peers, dict):
        for peer in peers.values():
            if isinstance(peer, dict):
                devices.append(_entry_to_device(peer, is_self=False))

    for lan in lan_devices:
        if lan["id"] not in linked_lan:
            devices.append(_lan_placeholder(lan, snapshot))

    _apply_live_wol(devices, wol_allowlist, config)
    assign_tiers(devices, primary=_primary_markers(config))

    summary = {
        "total": len(devices),
        "online": sum(1 for d in devices if d["status"] == "online"),
        "idle": sum(1 for d in devices if d["status"] == "idle"),
        "offline": sum(1 for d in devices if d["status"] == "offline"),
        "not_joined": sum(1 for d in devices if d["status"] == "not_joined"),
    }
    magic_suffix = (raw_json.get("MagicDNSSuffix") or "").strip(".")

    return {
        "mode": "live",
        **({"helpers_pending": True} if inventory is None else {}),
        "tailnet": magic_suffix or "local-tailnet",
        "notice": "" if peers else "No peers found. Check that your other devices have joined this tailnet.",
        "updated_at": snapshot.timestamp(),
        "summary": summary,
        "devices": devices,
    }


def get_fleet_status(
    demo: bool = False, windows_hostname: str = "Windows PC", *, wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> tuple[dict[str, Any], DeviceSnapshot | None]:
    """Keep the private configuration separate from the public fleet payload."""
    if demo:
        data = _demo_fleet()
        assign_tiers(data["devices"], demo=True)
        return data, None

    status = read_status()
    snapshot = device_inventory()
    if status is not None:
        data = _parse_status(status, snapshot, None, wol_allowlist)
        if status.get("BackendState") == "NeedsLogin":
            data.update(tailnet="unavailable", fleet_unavailable=True,
                        notice="This host’s key expired. Sign in to Tailscale on the host to reconnect.")
        return data, snapshot

    # Live mode never falls back to simulated demo devices.
    config = snapshot.config if snapshot else {}
    now = datetime.now(UTC)
    devices = [_lan_placeholder(lan, now) for lan in _lan_devices(config)]
    _apply_live_wol(devices, wol_allowlist, config)
    return {
        "mode": "live",
        **({"helpers_pending": True} if snapshot is None else {}),
        "tailnet": "unavailable",
        "fleet_unavailable": True,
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
    }, snapshot
