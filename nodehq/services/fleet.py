from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from nodehq.devices import DeviceSnapshot, device_inventory, load_wol_allowlist, local_devices as _local_config
from nodehq.services import map_overlays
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
DEVICE_KEY = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,126}[a-z0-9])?$")
SAFE_IMAGE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9 ._-]*\.(?:png|svg|jpg|jpeg|webp)$", re.IGNORECASE)
_PRIMARY_NAME_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:mac(?=$|[^a-z])|macbook|macstudio|macmini|macpro|imac|iphone|ipad)"
)


def normalize_device_key(raw: Any) -> str:
    """Normalize a hostname or identifier consistently across discovery, env, and storage."""
    if not isinstance(raw, str):
        return ""
    return raw.strip().rstrip(".").lower()


def is_safe_image(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    val = value.strip()
    return bool(val and ".." not in val and SAFE_IMAGE.fullmatch(val))


def is_recognized_icon(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    val = value.strip()
    return bool(val and (val.lower() in ICON_FILES or is_safe_image(val)))


def _is_valid_device_key(key: str) -> bool:
    return bool(key and ".." not in key and DEVICE_KEY.fullmatch(key))


def _synthetic_device_id(source: str) -> str:
    return "device-" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:24]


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
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = normalize_device_key(str(k))
        if key and isinstance(v, str) and v.strip():
            out[key] = v.strip()
    return out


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


def _icon_path(icon: str) -> str:
    if icon.lower() in ICON_FILES:
        return DEVICE_DIR + ICON_FILES[icon.lower()]
    if is_safe_image(icon):
        return DEVICE_DIR + icon.strip()
    return DEVICE_DIR + ICON_FILES["linux"]


def _lookup(mapping: dict[str, str], *keys: str) -> str | None:
    for key in keys:
        norm = normalize_device_key(key)
        if norm and norm in mapping:
            return mapping[norm]
    return None


def friendly_peer_name(hostname: str, os_name: str, dns_name: str = "", device_id: str = "") -> str:
    """Display name for a tailnet peer: local alias first, then generic cleanup."""
    dns_clean = normalize_device_key(dns_name)
    dns_short = dns_clean.split(".")[0] if dns_clean else ""
    keys = (device_id, hostname, dns_clean, dns_short)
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


def _tier_for(device: dict, explicit_primary: bool, *, original_name: str | None = None) -> str:
    if device.get("is_self"):
        return "primary"
    group = str(device.get("group") or "").strip().lower()
    if group in {"secondary", "other"}:
        return "other"
    if group or explicit_primary:
        return "primary"
    if device.get("lan_device"):
        return "primary"
    # Derive hardware tier from original device metadata only, never editable aliases.
    raw_name = device.get("name", "") if original_name is None else original_name
    blob = f"{device.get('id', '')} {raw_name} {device.get('hostname', '')} {device.get('os', '')}".lower()
    if "shared-to-user" in blob or "shared device" in blob:
        return "other"
    os_low = str(device.get("os") or "").lower()
    if any(m in os_low for m in ("macos", "windows", "ios", "ipados")):
        return "primary"
    if _PRIMARY_NAME_RE.search(blob):
        return "primary"
    return "other"


def _device_keys(devices: list[dict], known: set[str]) -> list[tuple[str, list[str], str]]:
    """Resolve unambiguous identifiers across LAN placeholders and joined peers.

    An exact ID owns its key ahead of a hostname, then a short DNS name.
    Equal-priority collisions belong to neither device.
    """
    candidates = []
    owners: dict[str, tuple[int, int | None]] = {}
    meta: list[tuple[str, str]] = []
    for index, d in enumerate(devices):
        names = d.pop("_names", [d["hostname"]])
        raw_id = d.pop("_raw_id", normalize_device_key(str(d.get("id") or "")))
        synthetic_id = d.pop("_synthetic_id", "")
        lan_id = normalize_device_key(str(d.get("lan_id") or ""))
        short = d.pop("_dns_short", "")
        ids = [lan_id, raw_id]
        # Retain synthetic IDs for ID-less / invalid-ID peers even when collisions resolve.
        if synthetic_id and (not raw_id or not _is_valid_device_key(raw_id) or synthetic_id in known):
            ids.append(synthetic_id)
        meta.append((raw_id, synthetic_id))
        choices: dict[str, int] = {}
        for rank, values in ((1, names), (2, ids), (0, [short])):
            for value in values:
                key = normalize_device_key(value)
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
    for index, (d, choices, (raw_id, synthetic_id)) in enumerate(zip(devices, candidates, meta)):
        owned = [k for k in choices if owners[k][1] == index]
        # Prioritize stable IDs (rank 2) over hostnames (rank 1) over DNS prefixes (rank 0)
        # for both existing-key selection and override lookup.
        keys = sorted(owned, key=lambda k: choices[k], reverse=True)
        existing = [k for k in keys if choices[k] > 0 and _is_valid_device_key(k) and k in known]
        # For devices without an existing override key, prefer hostname / full DNS name before IDs.
        # A rank-0 DNS prefix is only a compatibility lookup, never a new override target.
        eligible = [k for k in owned if choices[k] > 0 and _is_valid_device_key(k)]
        key = next((
            k for k in existing + eligible
            if k != "localhost" or k in existing
        ), None)
        if not key:
            base = synthetic_id or _synthetic_device_id(f"device:{index}:{d.get('id', '')}")
            key = base
            suffix = 1
            while key in owners:
                suffix += 1
                key = f"{base}-{suffix}"
            owners[key] = (2, index)
            keys.insert(0, key)

        if raw_id and owners.get(raw_id, (-1, None))[1] == index:
            fleet_id = raw_id
        else:
            fleet_id = key
        resolved.append((key, keys, fleet_id))
    return resolved


def _apply_overrides(devices: list[dict], config: dict[str, Any], *, include_settings: bool) -> None:
    aliases = _mapping(config.get("aliases"))
    env = environment_aliases()
    icons = {k: v for k, v in _mapping(config.get("icons")).items() if is_recognized_icon(v)}
    groups = _mapping(config.get("groups"))
    markers = config.get("primary")
    primary = {normalize_device_key(str(m)) for m in markers if normalize_device_key(str(m))} if isinstance(markers, list) else set()
    known = aliases.keys() | env.keys() | icons.keys() | groups.keys() | primary
    for d, (key, keys, fleet_id) in zip(devices, _device_keys(devices, known)):
        d["id"] = fleet_id
        original_name = d["name"]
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
        d["tier"] = _tier_for(d, bool(primary.intersection(keys)), original_name=original_name)
        d["group"] = group or ("Primary" if d["tier"] == "primary" else "Secondary")
    devices.sort(key=lambda d: 0 if d.get("tier") == "primary" else 1)


def _apply_live_wol(devices: list[dict[str, Any]], allowlist: tuple[tuple[str, str], ...] | None,
                    config: dict[str, Any]) -> None:
    allowed = load_wol_allowlist(config) if allowlist is None else dict(allowlist)
    for d in devices:
        orig_id = str(d.pop("_orig_id", "") or "")
        lan_id = str(d.get("lan_id") or "")
        fleet_id = str(d.get("id") or "")
        if d.get("status") == "not_joined" and lan_id:
            candidates = [lan_id]
        else:
            candidates = []
            if orig_id:
                candidates.append(orig_id)
            elif fleet_id and fleet_id.lower() != lan_id.lower():
                candidates.append(fleet_id)
            if lan_id:
                candidates.append(lan_id)
        match = next((c for c in candidates if c and c in allowed), None)
        d["wol_eligible"] = match is not None
        d["wol_id"] = match


def _lan_placeholder(lan: dict[str, Any], now: datetime, demo: bool = False) -> dict[str, Any]:
    return {
        "id": lan["id"],
        "history_available": valid_id(lan["id"]),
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
        **device_times(now),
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

    data = {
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
                "ip": "100.64.x.10",
                "role": "Local Tailscale Host",
                "os": "macOS (arm64)",
                "status": "online",
                "status_label": "This Host",
                **device_times(snapshot),
                "footer": f"100.64.x.10 · This host · Local AI {gen_tps} tok/s",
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
                "ip": "100.64.x.13",
                "role": "Tailnet Peer",
                "os": win_tel["os_version"] or "Windows 11 Pro",
                "status": win_tel["status"],
                "status_label": "Direct",
                **device_times(snapshot, expiry=snapshot + timedelta(days=4)),
                "footer": f"100.64.x.13 · Direct · {ram_free} GB RAM free",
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
                "ip": "100.64.x.14",
                "role": "Tailnet Peer",
                "os": "iOS",
                "status": "offline",
                "status_label": "Offline",
                **device_times(snapshot, seen=snapshot - timedelta(minutes=14)),
                "footer": "100.64.x.14",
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
                "ip": "100.64.x.22",
                "role": "iPadOS · Desk Display",
                "os": "iPadOS (arm64)",
                "status": "idle",
                "status_label": "Local",
                **device_times(snapshot),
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


    for device in data["devices"]:
        device["ip"] = map_overlays.mask_ip_for_demo(device["ip"])
        device["tailscale_ip"] = device["ip"]
        device["mac_address"] = map_overlays.mask_mac_for_demo(device.get("mac_address"))
        device["wifi_rssi_dbm"] = device["latency_ms"] = device["latency_updated_at"] = None
    return data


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
    raw_json: dict[str, Any], now: float | None = None, *, settings_config: dict[str, Any] | None = None,
    wol_allowlist: tuple[tuple[str, str], ...] | None = None,
    include_transport: bool = False,
) -> dict[str, Any]:
    """Convert tailscale status --json payload into normalized devices.

    Optional LAN devices from devices.local.json are auto-linked when a matching
    hostname joins Tailscale, and shown as "Not joined" until then.
    """
    return _parse_status(raw_json, device_inventory(), now, wol_allowlist, settings_config, include_transport)


def _parse_status(raw_json: dict[str, Any], inventory: DeviceSnapshot | None, now: float | None,
                  wol_allowlist: tuple[tuple[str, str], ...] | None, settings_config=None,
                  include_transport=False) -> dict[str, Any]:
    t = now if now is not None else time.time()
    snapshot = datetime.fromtimestamp(t, UTC)
    warn_days = warning_days()
    devices: list[dict[str, Any]] = []
    config = settings_config if settings_config is not None else (inventory.config if inventory else {})
    lan_devices = _lan_devices(config)
    linked_lan: set[str] = set()

    rows = []
    if isinstance(raw_json.get("Self"), dict):
        rows.append(("self", raw_json["Self"], True))
    rows.extend((f"peer:{key}", node, False) for key, node in (raw_json.get("Peer") or {}).items()
                if isinstance(node, dict))
    matches = _match_lan_devices(rows, lan_devices)

    def _entry_to_device(node: dict[str, Any], is_self: bool, source: str, lan) -> dict[str, Any]:
        ip = map_overlays.tailnet_ipv4(node.get("TailscaleIPs"))
        tailscale_ip = map_overlays.tailnet_connect_ip(node.get("TailscaleIPs"))
        latency_ms = None if is_self else map_overlays.peer_latency_ms(node)
        display_ip = ip or tailscale_ip
        dns_name = str(node.get("DNSName") or "").strip().rstrip(".")
        raw_host = str(node.get("HostName") or "").strip().rstrip(".")
        os_name = str(node.get("OS") or "unknown")
        online = bool(node.get("Online", is_self))
        # Active describes recent traffic, even for a peer that went offline.
        status = "online" if online else "offline"
        transport, relay = peer_transport(node)

        orig_node_id = str(node.get("ID") or "").strip()
        raw_id = normalize_device_key(orig_node_id)
        synthetic_id = _synthetic_device_id(source)
        dns_short = dns_name.split(".")[0] if dns_name else ""
        display_host = raw_host or dns_name or "unknown"
        if lan:
            linked_lan.add(lan["id"])

        display_name = lan["name"] if lan else _default_name(display_host, os_name, dns_short)
        role = lan["subtitle"] if lan else ("Local Tailscale Host" if is_self else "Tailnet Peer")
        status_label = "This host" if is_self and status != "offline" else status.title()
        if not is_self and online and transport != "UNKNOWN":
            status_label = transport_status_label(transport, relay)
        actions = ["local-ai", "terminal", "files", "screen"] if is_self else ["copy-ssh"]
        image = _icon_path(lan["icon"]) if lan else _automatic_image(raw_host or dns_name, os_name, dns_name)

        device = {
            "id": raw_id or synthetic_id,
            "name": display_name,
            "hostname": dns_name or raw_host or "unknown",
            "ip": ip,
            "tailscale_ip": tailscale_ip,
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
        # Keep cards usable without a stable ID, but never associate history
        # with a display name or an ID that the history route cannot accept.
        if not valid_id(node.get("ID")):
            device["history_available"] = False
        else:
            # Card URLs are lowercase. Ownership is case-sensitive.
            device["_stable_id"] = node["ID"]
        device["_names"] = [v for v in (raw_host, dns_name) if v]
        device["_orig_id"] = orig_node_id
        device["_raw_id"] = raw_id
        device["_synthetic_id"] = synthetic_id
        device["_dns_short"] = dns_short
        if include_transport:
            device["_transport"] = (transport, relay)
        if lan:
            device["_names"].insert(0, lan["hostname"])
            device["lan_id"] = lan["id"]
            device["lan_device"] = True
        return device

    for idx, (source, node, is_self) in enumerate(rows):
        devices.append(_entry_to_device(node, is_self, source, matches.get(idx)))

    for lan in lan_devices:
        if lan["id"] not in linked_lan:
            placeholder = _lan_placeholder(lan, snapshot)
            placeholder["lan_id"] = lan["id"]
            placeholder["_raw_id"] = normalize_device_key(lan["id"])
            placeholder["_synthetic_id"] = _synthetic_device_id(f"lan:{lan['id']}")
            devices.append(placeholder)

    _apply_overrides(devices, config, include_settings=settings_config is not None)
    _apply_live_wol(devices, wol_allowlist, config)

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
        **({"helpers_pending": True} if inventory is None else {}),
        "tailnet": magic_suffix or "local-tailnet",
        "notice": "" if peers else "No peers found. Check that your other devices have joined this tailnet.",
        "updated_at": snapshot.timestamp(),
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
    demo: bool = False, windows_hostname: str = "Windows PC", *, settings_config: dict[str, Any] | None = None,
    wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> tuple[dict[str, Any], DeviceSnapshot | None]:
    """Keep the private configuration separate from the public fleet payload."""
    if demo:
        data = _demo_fleet()
        for device in data["devices"]:
            device["tier"] = device.pop("tier_demo", "primary")
            device["group"] = "Primary" if device["tier"] == "primary" else "Secondary"
        data["devices"].sort(key=lambda d: d["tier"] != "primary")
        return data, None

    status = read_status()
    snapshot = device_inventory()
    if status is not None:
        data = _parse_status(status, snapshot, None, wol_allowlist, settings_config)
        add_host_network(data["devices"])
        if status.get("BackendState") == "NeedsLogin":
            data.update(tailnet="unavailable", fleet_unavailable=True,
                        notice="This host’s key expired. Sign in to Tailscale on the host to reconnect.")
        return data, snapshot

    # Live mode never falls back to simulated demo devices.
    config = settings_config if settings_config is not None else (snapshot.config if snapshot else {})
    now = datetime.now(UTC)
    devices = []
    for lan in _lan_devices(config):
        placeholder = _lan_placeholder(lan, now)
        placeholder["lan_id"] = lan["id"]
        placeholder["_raw_id"] = normalize_device_key(lan["id"])
        placeholder["_synthetic_id"] = _synthetic_device_id(f"lan:{lan['id']}")
        devices.append(placeholder)
    _apply_overrides(devices, config, include_settings=settings_config is not None)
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
