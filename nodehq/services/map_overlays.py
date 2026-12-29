"""Read-only network label sources. Never infer measurements from a route type."""

from __future__ import annotations

import ipaddress
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any


def tailnet_ipv4(addresses: object) -> str | None:
    if isinstance(addresses, list):
        for address in addresses:
            if not isinstance(address, str):
                continue
            try:
                ip = ipaddress.IPv4Address(address.strip())
            except ValueError:
                continue
            # Shared address space used for Tailscale IPv4 (RFC 6598).
            if ip.packed[0] == 100 and 64 <= ip.packed[1] <= 127:
                return str(ip)
    return None


def tailnet_connect_ip(addresses: object) -> str | None:
    """Return a validated Tailscale IPv4 or IPv6 connection address."""
    ipv4 = tailnet_ipv4(addresses)
    if ipv4 is not None:
        return ipv4
    if isinstance(addresses, list):
        for address in addresses:
            if not isinstance(address, str) or "%" in address:
                continue
            try:
                ip = ipaddress.IPv6Address(address.strip())
            except ValueError:
                continue
            if (ip.is_multicast or ip.is_loopback or ip.is_unspecified
                    or ip.is_link_local or ip.ipv4_mapped is not None):
                continue
            if ip.is_private or ip.is_global:
                return str(ip)
    return None


def normalize_mac(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if "-" in value and ":" in value:
        return None
    mac = value.strip().lower().replace("-", ":")
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        return None
    if mac == "00:" * 5 + "00" or int(mac[:2], 16) & 1:
        return None
    return mac


def mask_ip_for_demo(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        ip = ipaddress.IPv4Address(value.replace(".x.", ".0."))
    except ValueError:
        return None
    return f"100.64.x.{ip.packed[-1]}"


def mask_mac_for_demo(value: str | None) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"(?:xx:){5}[0-9a-fA-F]{2}", value):
        return value.lower()
    mac = normalize_mac(value)
    return "xx:" * 5 + mac[-2:] if mac else None


def duration_ms(value: object, *, unit: str = "") -> float | None:
    """Only accept a positive RTT with an explicit unit in the field or value."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(ms|s|us|µs|ns)?", str(value).strip())
    if not match:
        return None
    per_ms = {"s": 0.001, "ms": 1, "us": 1000, "µs": 1000, "ns": 1_000_000}
    units = match[2] or unit
    if units not in per_ms or (unit and units != unit):
        return None
    result = float(match[1]) / per_ms[units]
    return result if math.isfinite(result) and result > 0 else None


def peer_latency_ms(node: dict[str, Any]) -> float | None:
    if node.get("Online") is not True:
        return None
    # DERP region probe times measure only one leg, not the RTT to the peer.
    for key in ("LatencyMs", "LatencyMS", "latency_ms", "RTTMs", "RTTMS", "Latency", "RTT"):
        ms = duration_ms(node.get(key), unit="ms" if key.lower().endswith("ms") else "")
        if ms is not None:
            return ms
    return None


def parse_linux_wireless(text: str, interface: str | None = None) -> int | None:
    """Read the level column, ignoring link quality, noise and unsigned indices."""
    for line in text.splitlines():
        name, sep, data = line.partition(":")
        if not sep or (interface and name.strip() != interface):
            continue
        fields = data.split()
        if len(fields) >= 4 and re.fullmatch(r"-\d{1,3}\.?", fields[2]):
            level = int(fields[2].rstrip("."))
            if -127 <= level < 0:
                return level
    return None


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""


def _linux_network() -> tuple[int | None, str | None]:
    routes = []
    for row in _read("/proc/net/route").splitlines():
        f = row.split()
        if (len(f) >= 8 and f[1] == f[7] == "00000000" and f[6].isdigit()
                and re.fullmatch(r"[0-9a-fA-F]{1,8}", f[3]) and int(f[3], 16) & 1
                and re.fullmatch(r"[\w-][\w.-]*", f[0])):
            routes.append((int(f[6]), f[0]))
    if not routes:
        return None, None
    _, iface = min(routes)
    mac = normalize_mac(_read(f"/sys/class/net/{iface}/address"))
    return parse_linux_wireless(_read("/proc/net/wireless"), iface), mac


def _command(*args: str, timeout: float = 0.25) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, check=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def _mac_network() -> tuple[int | None, str | None]:
    route = _command("/sbin/route", "-n", "get", "default")
    match = re.search(r"^\s*interface:\s*(en\d+)\s*$", route, re.M)
    if not match:
        return None, None
    iface = match[1]
    ether = re.search(r"\bether\s+(\S+)", _command("/sbin/ifconfig", iface))
    mac = normalize_mac(ether[1]) if ether else None
    raw = _command("/usr/sbin/system_profiler", "SPAirPortDataType", "-json", timeout=1.5)
    try:
        for group in json.loads(raw)["SPAirPortDataType"]:
            for entry in group.get("spairport_airport_interfaces", []):
                if entry.get("_name") != iface:
                    continue
                current = entry.get("spairport_current_network_information", {})
                signal = re.match(r"(-\d{1,3})\s*dBm\b", current.get("spairport_signal_noise", ""))
                if signal and -127 <= int(signal[1]) < 0:
                    return int(signal[1]), mac
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return None, mac


# One in-flight read across both routes, including when a procfs driver stalls.
_lock = threading.Lock()
_sample: tuple[int | None, str | None] = (None, None)
_expires = 0.0
_worker: threading.Thread | None = None
_generation = 0


def reset_local_network_cache() -> None:
    global _sample, _expires, _worker, _generation
    with _lock:
        _generation += 1
        _sample = (None, None)
        _expires = 0.0
        _worker = None


def _refresh(generation: int) -> None:
    global _sample, _expires
    result = (None, None)
    if sys.platform == "darwin":
        result = _mac_network()
    elif sys.platform.startswith("linux"):
        result = _linux_network()
    with _lock:
        if _generation == generation:
            _sample, _expires = result, time.monotonic() + 30


def local_network() -> tuple[int | None, str | None]:
    global _worker
    with _lock:
        if time.monotonic() < _expires:
            return _sample
        if _worker is None or not _worker.is_alive():
            gen = _generation
            _worker = threading.Thread(target=_refresh, args=(gen,), name="nodehq-interface", daemon=True)
            _worker.start()
        worker = _worker
    worker.join(timeout=0.1)
    with _lock:
        return _sample if time.monotonic() < _expires else (None, None)
