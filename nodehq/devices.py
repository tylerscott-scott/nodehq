"""Local device configuration and the effective live Wake-on-LAN allowlist."""

import json
import logging
import os
import stat
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from nodehq.services.v2_services import UnknownDeviceError, build_magic_packet, validate_device_id

logger = logging.getLogger(__name__)


class Generation(NamedTuple):
    path: Path
    identity: tuple[int, int, int, int, int] | None


@dataclass(frozen=True, repr=False)
class DeviceSnapshot:
    """Private input to one inventory. Never include it in a fleet response."""
    generation: Generation
    config: dict[str, Any]


@lru_cache(maxsize=1)
def _read_devices(generation: Generation) -> dict[str, Any]:
    # Exceptions must leave the cache empty so this same file can be retried.
    return read_devices(generation.path)


def read_devices(path: Path) -> dict[str, Any]:
    """Uncached read. Authorization must distinguish an unreadable file from a missing one."""
    def nonblocking(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0))

    with open(path, encoding="utf-8", opener=nonblocking) as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            return {}
        data = json.load(source)
    if not isinstance(data, dict):
        raise ValueError
    return data


def devices_path() -> Path:
    return Path(os.getenv("NODEHQ_DEVICES_FILE", "").strip() or "devices.local.json").absolute()


def device_generation() -> Generation:
    """Detect replacement, symlink retargeting and in-place changes."""
    path = devices_path()
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return Generation(path, None)
    return Generation(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def clear_devices_cache() -> None:
    _read_devices.cache_clear()

def device_inventory() -> DeviceSnapshot | None:
    """Return the config and its private cache key. An absent file is empty."""
    try:
        generation = device_generation()
    except OSError:
        logger.warning("Cannot read devices.local.json configuration")
        return None
    try:
        return DeviceSnapshot(generation, _read_devices(generation) if generation.identity else {})
    except (OSError, ValueError, RecursionError):
        logger.warning("Invalid devices.local.json configuration; expected a JSON object")
        return None


def local_devices() -> dict[str, Any]:
    snapshot = device_inventory()
    return snapshot.config if snapshot else {}


def load_wol_allowlist(config: dict[str, Any] | None = None) -> dict[str, str]:
    targets: dict[str, str] = {}

    def merge(mapping: Any, source: str, *, strict: bool = False) -> None:
        try:
            if not isinstance(mapping, dict):
                raise ValueError
            validated = {}
            for device, mac in mapping.items():
                if not isinstance(device, str) or not isinstance(mac, str):
                    raise ValueError
                device, mac = device.strip(), mac.strip()
                validate_device_id(device)
                build_magic_packet(mac)
                validated[device] = mac
            targets.update(validated)
        except (ValueError, UnknownDeviceError):
            message = f"Invalid {source}. Expected an object mapping device IDs to MAC addresses."
            if strict:
                raise ValueError(message) from None
            logger.warning(message)

    if config is None:
        config = local_devices()
    lan_devices = config.get("lan_devices", [])
    if isinstance(lan_devices, list):
        for lan in lan_devices:
            if isinstance(lan, dict) and lan.get("mac"):
                if isinstance(lan.get("id"), str):
                    merge({lan["id"]: lan["mac"]}, "devices.local.json lan_devices")
                else:
                    logger.warning("Invalid devices.local.json lan_devices entry without a device ID")
    else:
        logger.warning("Invalid devices.local.json lan_devices; expected an array")
    merge(config.get("WOL_ALLOWLIST_JSON", {}), "devices.local.json WOL_ALLOWLIST_JSON")
    for name in ("WOL_ALLOWLIST_JSON", "WOL_DEVICES_JSON"):
        raw = os.environ.get(name, "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            merge(parsed, name, strict=name == "WOL_ALLOWLIST_JSON")
    return targets
