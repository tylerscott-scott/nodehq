from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from typing import Any

from nodehq.devices import load_wol_allowlist, local_devices as _local_config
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
DEVICE_KEY = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,126}[a-z0-9])?$")
SAFE_IMAGE = re.compile(r"^[A-Za-z0-9._-]+\.(png|svg|jpg|jpeg|webp)$")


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


def _mapping(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip().lower(): v.strip() for k, v in raw.items() if isinstance(v, str) and v.strip()}


def environment_aliases() -> dict[str, str]:
    return _mapping(_json_env("NODEHQ_ALIASES"))


def _lan_devices(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Optional non-Tailscale LAN devices to show until a matching host joins."""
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
    if icon.lower() in ICON_FILES:
        return DEVICE_DIR + ICON_FILES[icon.lower()]
    if SAFE_IMAGE.fullmatch(icon):
        return DEVICE_DIR + icon
    return DEVICE_DIR + ICON_FILES["linux"]


def _lookup(mapping: dict[str, str], *keys: str) -> str | None:
    for key in keys:
        if key and key.strip().lower() in mapping:
            return mapping[key.strip().lower()]
    return None


def friendly_peer_name(hostname: str, os_name: str, dns_name: str = "", device_id: str = "") -> str:
    """Display name for a tailnet peer: local alias first, then generic cleanup."""
    dns_short = (dns_name or "").split(".")[0]
    keys = (hostname, dns_name, dns_short, device_id)
    return (_lookup(environment_aliases(), *keys)
            or _lookup(_mapping(_local_config().get("aliases")), *keys)
            or _default_name(hostname, os_name, dns_short))


def _default_name(hostname: str, os_name: str, dns_short: str) -> str:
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


def _tier_for(device: dict, explicit_primary: bool) -> str:
    if device.get("is_self"):
        return "primary"
    group = str(device.get("group") or "").strip().lower()
    if group in {"secondary", "other"}:
        return "other"
    if group or explicit_primary:
        return "primary"
    blob = f"{device.get('id', '')} {device.get('name', '')} {device.get('hostname', '')} {device.get('os', '')}".lower()
    if device.get("lan_device"):
        return "primary"
    if "shared-to-user" in blob or "shared device" in blob:
        return "other"
    os_low = str(device.get("os") or "").lower()
    if any(m in os_low for m in ("macos", "windows", "ios", "ipados")):
        return "primary"
    if any(m in blob for m in ("mac", "iphone", "ipad")):
        return "primary"
    return "other"


def _device_keys(devices: list[dict], known: set[str]) -> list[tuple[str, list[str]]]:
    """Resolve unambiguous identifiers across LAN placeholders and joined peers.

    An exact ID owns its key ahead of a hostname, then a short DNS name.
    Equal-priority collisions belong to neither device.
    """
    candidates = []
    owners: dict[str, tuple[int, int | None]] = {}
    for index, d in enumerate(devices):
        names = d.pop("_names", [d["hostname"]])
        ids = [d.get("lan_id", ""), d["id"]]
        choices = {}
        short = d.pop("_dns_short", "")
        for rank, values in ((1, names), (2, ids), (0, [short])):
            for value in values:
                key = value.strip().rstrip(".").lower()
                if not key:
                    continue
                if key in choices and choices[key] >= rank:
                    continue
                choices[key] = rank
                previous, owner = owners.get(key, (-1, None))
                if rank > previous:
                    owners[key] = (rank, index)
                elif rank == previous and owner != index:
                    owners[key] = (rank, None)
        candidates.append(choices)

    resolved = []
    for index, (d, choices) in enumerate(zip(devices, candidates)):
        source = d.pop("_source", "lan")
        keys = [k for k in choices if owners[k][1] == index]
        # Prefer the configured hostname, then DNS name or stable ID. A DNS
        # prefix is only a compatibility lookup for existing short overrides.
        existing = [k for k in keys if k in known]
        key = next((
            k for k in existing + keys
            if DEVICE_KEY.fullmatch(k) and ".." not in k and (k != "localhost" or k in existing)
        ), None)
        if not key:
            # A host without a usable ID (for example an older CLI) still
            # needs a stable, valid target for new overrides.
            identity = json.dumps([source, d["id"], d["hostname"]])
            base = "device-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
            key = base
            suffix = 1
            while key in owners:
                suffix += 1
                key = f"{base}-{suffix}"
            owners[key] = (2, index)
            keys.append(key)
        resolved.append((key, keys))
    return resolved


def _apply_overrides(devices: list[dict], config: dict[str, Any], *, include_settings: bool) -> None:
    aliases = _mapping(config.get("aliases"))
    env = environment_aliases()
    icons = _mapping(config.get("icons"))
    groups = _mapping(config.get("groups"))
    markers = config.get("primary")
    primary = {str(m).strip().lower() for m in markers} if isinstance(markers, list) else set()
    known = aliases.keys() | env.keys() | icons.keys() | groups.keys() | primary
    for d, (key, keys) in zip(devices, _device_keys(devices, known)):
        managed = _lookup(env, *keys)
        if include_settings:
            d["settings_key"] = key
            d["override_keys"] = keys
            d["alias_read_only"] = bool(managed)
            d["automatic_image"] = d["image"]
        d["name"] = managed or _lookup(aliases, *keys) or d["name"]
        icon = _lookup(icons, *keys)
        if icon:
            d["image"] = _icon_path(icon)
        group = _lookup(groups, *keys)
        if group:
            d["group"] = group
        d["tier"] = _tier_for(d, bool(primary.intersection(keys)))
        d["group"] = group or ("Primary" if d["tier"] == "primary" else "Secondary")
    devices.sort(key=lambda d: 0 if d.get("tier") == "primary" else 1)


def wol_allowlist_ids(allowlist: tuple[tuple[str, str], ...] | None = None) -> set[str]:
    return set(load_wol_allowlist() if allowlist is None else dict(allowlist))


def _apply_live_wol(devices: list[dict[str, Any]], allowlist: tuple[tuple[str, str], ...] | None) -> None:
    allowed = wol_allowlist_ids(allowlist)
    for d in devices:
        candidates = [str(d.get("id") or ""), str(d.get("lan_id") or "")]
        match = next((c for c in candidates if c and c in allowed), None)
        d["wol_eligible"] = match is not None
        d["wol_id"] = match


def _lan_placeholder(lan: dict[str, Any], demo: bool = False) -> dict[str, Any]:
    return {
        "id": lan["id"],
        "name": lan["name"],
        "hostname": lan["hostname"],
        "ip": "—" if demo or not lan["lan_ip"] else lan["lan_ip"],
        "role": lan["subtitle"],
        "os": lan["os"],
        "status": "not_joined",
        "status_label": "Not joined",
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
    wave = math.sin(t / 7.0)
    wave2 = math.cos(t / 11.0)
    win_tel = get_windows_telemetry(demo=True, hostname=windows_hostname)
    gen_tps = round(40.2 + 1.4 * wave, 1)
    ram_free = round(win_tel["memory_total_gb"] - win_tel["memory_used_gb"], 1) if (win_tel["memory_total_gb"] and win_tel["memory_used_gb"]) else 19.4

    return {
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
                "ip": "100.64.10.10",
                "role": "Local Tailscale Host",
                "os": "macOS (arm64)",
                "status": "online",
                "status_label": "This Host",
                "footer": f"100.64.10.10 · This host · Local AI {gen_tps} tok/s",
                "image": "/static/devices/mini-pc.png",
                "latency_ms": round(1.2 + 0.3 * abs(wave), 1),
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
                "ip": "100.64.10.13",
                "role": "Tailnet Peer",
                "os": win_tel["os_version"] or "Windows 11 Pro",
                "status": win_tel["status"],
                "status_label": "Direct",
                "footer": f"100.64.10.13 · Direct · {ram_free} GB RAM free",
                "image": "/static/devices/mini-pc.png",
                "latency_ms": round(2.6 + 0.5 * abs(wave2), 1),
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
                "ip": "100.64.10.14",
                "role": "Tailnet Peer",
                "os": "iOS",
                "status": "online",
                "status_label": "Direct",
                "footer": f"100.64.10.14 · Direct · {round(18.2 + 2.4 * abs(wave), 1)} ms",
                "image": "/static/devices/iphone.png",
                "latency_ms": round(18.2 + 2.4 * abs(wave), 1),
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
                "footer": "Build server · Ready",
                "image": "/static/devices/mini-pc.png",
                "latency_ms": round(14.1 + 1.2 * abs(wave), 1),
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


def _automatic_image(name: str, os_name: str, dns_name: str = "") -> str:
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
    raw_json: dict[str, Any], now: float | None = None, *, settings_config: dict[str, Any] | None = None,
    wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    """Convert tailscale status --json payload into normalized devices.

    Optional LAN devices from devices.local.json are auto-linked when a matching
    hostname joins Tailscale, and shown as "Not joined" until then.
    """
    t = now if now is not None else time.time()
    devices: list[dict[str, Any]] = []
    config = _local_config() if settings_config is None else settings_config
    lan_devices = _lan_devices(config)
    linked_lan: set[str] = set()

    def _entry_to_device(node: dict[str, Any], is_self: bool, source: str) -> dict[str, Any]:
        ips = node.get("TailscaleIPs") or []
        ip = ips[0] if ips else "—"
        dns_name = (node.get("DNSName") or "").rstrip(".")
        host = node.get("HostName") or dns_name.split(".")[0] or "unknown"
        os_name = node.get("OS") or "unknown"
        online = bool(node.get("Online", is_self))
        active = bool(node.get("Active", online))
        status = "online" if online else ("idle" if active else "offline")
        transport, relay = peer_transport(node)

        dev_id = str(node.get("ID") or host).lower()
        dns_short = dns_name.split(".")[0]
        hostnames = {str(host).lower(), dns_name.lower(), dns_short.lower()}
        lan = next((lan for lan in lan_devices if hostnames.intersection([lan["hostname"].lower(), *lan["match"]])), None)
        if lan:
            linked_lan.add(lan["id"])

        display_name = lan["name"] if lan else _default_name(host, os_name, dns_short)
        role = lan["subtitle"] if lan else ("Local Tailscale Host" if is_self else "Tailnet Peer")
        status_label = "This host" if is_self else status.title()
        if not is_self and online and transport != "UNKNOWN":
            status_label = f"DERP {relay}" if relay else "Direct"
        actions = ["local-ai", "terminal", "files", "screen"] if is_self else ["copy-ssh"]
        image = _icon_path(lan["icon"]) if lan else _automatic_image(host, os_name, dns_name)

        device = {
            "id": dev_id,
            "name": display_name,
            "hostname": dns_name or host,
            "ip": ip,
            "role": role,
            "os": os_name,
            "status": status,
            "status_label": status_label,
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
        device["_names"] = [host, dns_name]
        device["_dns_short"] = dns_short
        device["_source"] = source
        if lan:
            device["_names"].insert(0, lan["hostname"])
            device["lan_id"] = lan["id"]
            device["lan_device"] = True
        return device

    self_node = raw_json.get("Self")
    if isinstance(self_node, dict):
        devices.append(_entry_to_device(self_node, is_self=True, source="self"))

    peers = raw_json.get("Peer") or {}
    if isinstance(peers, dict):
        for peer_key, peer in peers.items():
            if isinstance(peer, dict):
                devices.append(_entry_to_device(peer, is_self=False, source=f"peer:{peer_key}"))

    for lan in lan_devices:
        if lan["id"] not in linked_lan:
            devices.append(_lan_placeholder(lan, demo=False))

    _apply_live_wol(devices, wol_allowlist)
    _apply_overrides(devices, config, include_settings=settings_config is not None)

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
        "tailnet": magic_suffix or "local-tailnet",
        "notice": "" if peers else "No peers found. Check that your other devices have joined this tailnet.",
        "updated_at": round(t, 2),
        "summary": summary,
        "devices": devices,
    }


def get_fleet_status(
    demo: bool = False, windows_hostname: str = "Windows PC", *, settings_config: dict[str, Any] | None = None,
    wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    if demo:
        data = _demo_fleet()
        for d in data["devices"]:
            d["tier"] = d.pop("tier_demo", "primary")
            d["group"] = "Primary" if d["tier"] == "primary" else "Secondary"
        data["devices"].sort(key=lambda d: d["tier"] != "primary")
        return data

    status = read_status()
    if status is not None:
        return parse_tailscale_status(status, settings_config=settings_config, wol_allowlist=wol_allowlist)

    # Live mode never falls back to simulated demo devices.
    config = _local_config() if settings_config is None else settings_config
    devices = [_lan_placeholder(lan, demo=False) for lan in _lan_devices(config)]
    _apply_live_wol(devices, wol_allowlist)
    _apply_overrides(devices, config, include_settings=settings_config is not None)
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
