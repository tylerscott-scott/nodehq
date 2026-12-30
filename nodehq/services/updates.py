"""Combine cached machine readings with the matching fleet entry only."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from nodehq.helper import updates as local


def _count(value: Any) -> bool:
    return value is None or (type(value) is int and 0 <= value < 1_000_000)


def _flag(value: Any) -> bool:
    return value is None or type(value) is bool


def validate_updates(data: Any, sampled_at: float) -> dict[str, Any] | None:
    """Reject malformed extensions without sacrificing the original v1 counters."""
    if not isinstance(data, dict) or data.keys() != {
        "os", "tailscale", "containers", "boot_time", "uptime_seconds", "reboot_required"
    }:
        return None
    os_info, ts, docker = data["os"], data["tailscale"], data["containers"]
    if (not isinstance(os_info, dict) or os_info.keys() != {"name", "version", "pending_updates"}
            or not _count(os_info["pending_updates"])
            or not isinstance(ts, dict) or ts.keys() != {"version", "update_available"}
            or not _flag(ts["update_available"]) or not _flag(data["reboot_required"])):
        return None
    name = os_info["name"]
    if name is not None and (not isinstance(name, str) or name not in local.OS_NAMES):
        return None
    for version, pattern in ((os_info["version"], local.OS_VERSION), (ts["version"], local.CLIENT_VERSION)):
        if version is not None and (not isinstance(version, str) or not pattern.fullmatch(version)):
            return None
    if docker is not None and (
        not isinstance(docker, dict) or docker.keys() != {"running", "oldest_image_age_days"}
        or docker["running"] is None or not all(_count(v) for v in docker.values())
    ):
        return None
    boot, uptime = data["boot_time"], data["uptime_seconds"]
    if boot is not None or uptime is not None:
        if type(uptime) is not int or not 0 <= uptime < 2**32 or not isinstance(boot, str):
            return None
        try:
            when = datetime.fromisoformat(boot)
            if when.tzinfo != timezone.utc or boot != when.isoformat(timespec="seconds"):
                return None
            # Both reported values truncate fractions. The other counters can
            # take another 650 ms before the helper stamps the whole sample.
            elapsed = int(sampled_at) - int(when.timestamp())
            if not uptime <= elapsed <= uptime + 2:
                return None
        except ValueError:
            return None
    return data


# OS, version, pending, client version, client update, running containers, image age, uptime.
_DEMO = {
    "workstation": ("macOS", "15.2", 1, "1.80.2", False, 3, 12, 183600),
    "windows-pc": ("Windows", "11", None, "1.78.1", True, 2, 34, 412800),
    "mini-pc": ("Ubuntu", "24.04.1 LTS", 6, "1.80.2", False, 7, 93, 1285200),
    "iphone": ("iOS", "18.3", 0, "1.80.2", False, None, None, 82200),
    "ipad": ("iPadOS", "18.2", 1, "1.80.2", False, None, None, 363600),
    "gaming-pc": ("Windows", "11", None, None, None, None, None, None),
}
_DEMO_START = int(time.time())


def demo_updates(device_id: str, *, sampled_at: int | None = None) -> dict[str, Any]:
    name, version, pending, client, flag, running, days, age = _DEMO[device_id]
    boot = _DEMO_START - age if age is not None else None
    now = int(time.time()) if sampled_at is None else sampled_at
    return {
        "os": {"name": name, "version": version, "pending_updates": pending},
        "tailscale": {"version": client, "update_available": flag},
        "containers": {"running": running, "oldest_image_age_days": days} if running is not None else None,
        "boot_time": datetime.fromtimestamp(boot, timezone.utc).isoformat() if boot else None,
        "uptime_seconds": max(0, now - boot) if boot else None,
        "reboot_required": True if device_id == "mini-pc" else None,
    }


def for_device(device: dict[str, Any], *, demo: bool, timeout: float = 0.05) -> dict[str, Any]:
    if demo:
        return demo_updates(device["id"])
    helper = device.get("helper", {})
    if device.get("is_self"):
        sample = local.collect_updates(timeout)
    elif helper.get("state") == "live" and helper.get("updates"):
        sample = helper["updates"]
    else:
        # A remote machine never inherits the dashboard host's measurements.
        os_label = str(device.get("os") or "").split(" · ")[0].strip()
        name = next((n for n in local.OS_NAMES if os_label.lower() == n.lower()
                     or os_label.lower().startswith(n.lower() + " ")), None)
        version = os_label[len(name):].strip() if name else ""
        sample = {
            "os": {"name": name, "version": version if local.OS_VERSION.fullmatch(version) else None,
                   "pending_updates": None},
            "containers": None, "boot_time": None, "uptime_seconds": None, "reboot_required": None,
        }
    ts = device.get("tailscale", {})
    measured = sample.get("tailscale", {})
    if device.get("is_self"):
        # The fleet CLI status can be newer than the local daemon cache.
        measured, ts = ts, measured
    version, advice = measured.get("version"), measured.get("update_available")
    if version is None and advice is None:
        version, advice = ts.get("version"), ts.get("update_available")
    elif version and version == ts.get("version") and advice is None:
        advice = ts.get("update_available")
    return {**sample, "tailscale": {"version": version, "update_available": advice}}


def update_count(info: dict[str, Any]) -> int | None:
    pending = info["os"]["pending_updates"]
    client = info["tailscale"]["update_available"]
    if pending is None and client is None:
        return None
    return (pending or 0) + int(client is True)


def attach_counts(devices: list[dict[str, Any]], *, demo: bool) -> None:
    for device in devices:
        device["update_count"] = update_count(for_device(device, demo=demo))
