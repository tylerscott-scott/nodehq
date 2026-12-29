"""Validated read/write management for local device display overrides (devices.local.json)."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nodehq.devices import clear_devices_cache, devices_file_path, local_devices
from nodehq.services.fleet import DEVICE_DIR, ICON_FILES, get_fleet_status

logger = logging.getLogger(__name__)

STATIC_DEVICES_DIR = Path(__file__).resolve().parent.parent / "static" / "devices"
MAX_ENTRIES = 200
MAX_KEY_LEN = 128
MAX_ALIAS_LEN = 64
MAX_GROUP_LEN = 32
_KEY_RE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,126}[a-z0-9])?$")
_WRITE_LOCK = threading.Lock()

ICON_LABELS: dict[str, str] = {
    "mac": "Mac Studio",
    "windows": "Windows PC",
    "gaming": "Gaming PC",
    "linux": "Mini PC / Linux",
    "iphone": "iPhone",
    "ipad": "iPad",
    "ai": "AI Node",
    "shared": "Shared Device",
}
_FILENAME_TO_KEY: dict[str, str] = {filename.lower(): key for key, filename in ICON_FILES.items()}


class DeviceSettingsValidationError(ValueError):
    """Raised when a device settings payload fails strict input validation."""


class DeviceSettingsConflictError(RuntimeError):
    """Raised when the existing devices.local.json file cannot be safely merged."""


@dataclass(frozen=True)
class ValidatedDeviceSettings:
    aliases: dict[str, str]
    icons: dict[str, str]
    primary: list[str]
    groups: dict[str, str]


def available_icons() -> list[dict[str, str]]:
    """Return the allowlist of shipped device icons present in static/devices/."""
    out: list[dict[str, str]] = []
    for key, filename in ICON_FILES.items():
        if (STATIC_DEVICES_DIR / filename).is_file():
            out.append({
                "key": key,
                "label": ICON_LABELS.get(key, key.title()),
                "filename": filename,
                "url": DEVICE_DIR + filename,
            })
    return out


def allowed_icon_keys() -> set[str]:
    return {item["key"] for item in available_icons()}


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_key(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str):
        raise DeviceSettingsValidationError(f"{field_name} keys must be strings")
    key = raw.strip().lower()
    if not key or len(key) > MAX_KEY_LEN or ".." in key or not _KEY_RE.fullmatch(key):
        raise DeviceSettingsValidationError(
            f"Invalid device key in {field_name}: use 1-{MAX_KEY_LEN} letters, digits, '.', '_' or '-'"
        )
    return key


def _validate_text(raw: Any, field_name: str, max_len: int) -> str:
    if not isinstance(raw, str):
        raise DeviceSettingsValidationError(f"{field_name} values must be strings")
    if _has_control_chars(raw):
        raise DeviceSettingsValidationError(f"{field_name} cannot contain control characters")
    text = raw.strip()
    if not text:
        raise DeviceSettingsValidationError(f"{field_name} values cannot be empty")
    if len(text) > max_len:
        raise DeviceSettingsValidationError(f"{field_name} values must be at most {max_len} characters")
    return text


def validate_device_settings(payload: Any) -> ValidatedDeviceSettings:
    """Validate and normalize a PUT /api/settings/devices payload."""
    if not isinstance(payload, dict):
        raise DeviceSettingsValidationError("Expected a JSON object")

    allowed_fields = {"aliases", "icons", "primary", "groups"}
    unknown = sorted(set(payload.keys()) - allowed_fields)
    if unknown:
        raise DeviceSettingsValidationError(f"Unsupported fields: {', '.join(unknown)}")

    raw_aliases = payload.get("aliases", {})
    raw_icons = payload.get("icons", {})
    raw_primary = payload.get("primary", [])
    raw_groups = payload.get("groups", {})

    if not isinstance(raw_aliases, dict):
        raise DeviceSettingsValidationError("aliases must be an object")
    if not isinstance(raw_icons, dict):
        raise DeviceSettingsValidationError("icons must be an object")
    if not isinstance(raw_primary, list):
        raise DeviceSettingsValidationError("primary must be an array")
    if not isinstance(raw_groups, dict):
        raise DeviceSettingsValidationError("groups must be an object")

    if len(raw_aliases) > MAX_ENTRIES or len(raw_icons) > MAX_ENTRIES or len(raw_primary) > MAX_ENTRIES or len(raw_groups) > MAX_ENTRIES:
        raise DeviceSettingsValidationError(f"At most {MAX_ENTRIES} entries are allowed per section")

    aliases: dict[str, str] = {}
    for k, v in raw_aliases.items():
        key = _validate_key(k, "aliases")
        aliases[key] = _validate_text(v, "aliases", MAX_ALIAS_LEN)

    valid_icons = allowed_icon_keys()
    icons: dict[str, str] = {}
    for k, v in raw_icons.items():
        key = _validate_key(k, "icons")
        if not isinstance(v, str):
            raise DeviceSettingsValidationError("icons values must be strings")
        icon_key = v.strip().lower()
        if icon_key not in valid_icons:
            raise DeviceSettingsValidationError(f"Unsupported icon key '{icon_key}'")
        icons[key] = icon_key

    primary: list[str] = []
    seen_primary: set[str] = set()
    for item in raw_primary:
        key = _validate_key(item, "primary")
        if key not in seen_primary:
            seen_primary.add(key)
            primary.append(key)

    groups: dict[str, str] = {}
    for k, v in raw_groups.items():
        key = _validate_key(k, "groups")
        groups[key] = _validate_text(v, "groups", MAX_GROUP_LEN)

    return ValidatedDeviceSettings(
        aliases=aliases,
        icons=icons,
        primary=primary,
        groups=groups,
    )


def _normalize_icon_key(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    val = raw.strip().lower()
    if val in ICON_FILES:
        return val
    basename = val.rsplit("/", 1)[-1]
    return _FILENAME_TO_KEY.get(basename, "")


def _clean_stored_overrides(raw: dict[str, Any]) -> tuple[dict[str, str], dict[str, str], list[str], dict[str, str]]:
    aliases: dict[str, str] = {}
    if isinstance(raw.get("aliases"), dict):
        for k, v in raw["aliases"].items():
            key, val = str(k).strip().lower(), str(v).strip()
            if key and val:
                aliases[key] = val

    icons: dict[str, str] = {}
    if isinstance(raw.get("icons"), dict):
        valid = allowed_icon_keys()
        for k, v in raw["icons"].items():
            key = str(k).strip().lower()
            norm = _normalize_icon_key(v)
            if key and norm in valid:
                icons[key] = norm

    primary: list[str] = []
    seen: set[str] = set()
    if isinstance(raw.get("primary"), list):
        for item in raw["primary"]:
            key = str(item).strip().lower()
            if key and key not in seen:
                seen.add(key)
                primary.append(key)

    groups: dict[str, str] = {}
    if isinstance(raw.get("groups"), dict):
        for k, v in raw["groups"].items():
            key, val = str(k).strip().lower(), str(v).strip()
            if key and val:
                groups[key] = val

    return aliases, icons, primary, groups


def _canonical_device_key(device: dict[str, Any], known_keys: set[str]) -> str:
    hostname = str(device.get("hostname") or "").strip().rstrip(".").lower()
    short_host = hostname.split(".")[0] if hostname else ""
    dev_id = str(device.get("id") or "").strip().lower()
    lan_id = str(device.get("lan_id") or "").strip().lower()

    for candidate in (short_host, hostname, lan_id, dev_id):
        if candidate and candidate in known_keys:
            return candidate
    for candidate in (short_host, lan_id, dev_id, hostname):
        if candidate and candidate != "localhost" and _KEY_RE.fullmatch(candidate):
            return candidate
    return dev_id or short_host or "device"


def get_device_settings(
    *,
    demo: bool = False,
    windows_hostname: str = "Windows PC",
    wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    """Build the Settings Screen payload without exposing secrets or host paths."""
    icons_catalog = available_icons()

    if demo:
        fleet = get_fleet_status(demo=True, windows_hostname=windows_hostname)
        demo_devices: list[dict[str, Any]] = []
        demo_primary: list[str] = []
        for dev in fleet.get("devices") or []:
            key = _canonical_device_key(dev, set())
            eff_icon = _normalize_icon_key(dev.get("image")) or "linux"
            is_primary = dev.get("tier") != "other"
            if is_primary:
                demo_primary.append(key)
            demo_devices.append({
                "key": key,
                "id": str(dev.get("id") or key),
                "hostname": str(dev.get("hostname") or key),
                "name": str(dev.get("name") or key),
                "alias": "",
                "icon": eff_icon,
                "effective_icon": eff_icon,
                "image": str(dev.get("image") or (DEVICE_DIR + ICON_FILES["linux"])),
                "os": str(dev.get("os") or ""),
                "status": str(dev.get("status") or "unknown"),
                "is_self": bool(dev.get("is_self")),
                "lan_device": bool(dev.get("lan_device")),
                "primary": is_primary,
                "tier": str(dev.get("tier") or ("primary" if is_primary else "other")),
                "group": str(dev.get("group") or ("Primary" if is_primary else "Secondary")),
            })
        return {
            "mode": "demo",
            "read_only": True,
            "aliases": {},
            "icons": {},
            "primary": demo_primary,
            "groups": {},
            "available_icons": icons_catalog,
            "devices": demo_devices,
        }

    stored = local_devices()
    aliases, icons, primary, groups = _clean_stored_overrides(stored)
    known_keys = set(aliases) | set(icons) | set(primary) | set(groups)

    fleet = get_fleet_status(
        demo=False,
        windows_hostname=windows_hostname,
        wol_allowlist=wol_allowlist,
    )

    rows: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for dev in fleet.get("devices") or []:
        key = _canonical_device_key(dev, known_keys)
        seen_keys.add(key)
        eff_icon = icons.get(key) or _normalize_icon_key(dev.get("image")) or "linux"
        is_primary = dev.get("tier") != "other"
        group_val = groups.get(key) or str(dev.get("group") or ("Primary" if is_primary else "Secondary"))
        rows.append({
            "key": key,
            "id": str(dev.get("id") or key),
            "hostname": str(dev.get("hostname") or key),
            "name": str(dev.get("name") or key),
            "alias": aliases.get(key, ""),
            "icon": icons.get(key, ""),
            "effective_icon": eff_icon,
            "image": str(dev.get("image") or (DEVICE_DIR + ICON_FILES[eff_icon])),
            "os": str(dev.get("os") or ""),
            "status": str(dev.get("status") or "unknown"),
            "is_self": bool(dev.get("is_self")),
            "lan_device": bool(dev.get("lan_device")),
            "primary": is_primary,
            "tier": str(dev.get("tier") or ("primary" if is_primary else "other")),
            "group": group_val,
        })

    # Include any saved overrides for devices not currently discovered in the fleet.
    for key in sorted(known_keys - seen_keys):
        icon_key = icons.get(key, "")
        eff_icon = icon_key or "linux"
        group_val = groups.get(key, "")
        in_primary = key in primary or (bool(group_val) and group_val.lower() not in {"secondary", "other"})
        rows.append({
            "key": key,
            "id": key,
            "hostname": key,
            "name": aliases.get(key) or key,
            "alias": aliases.get(key, ""),
            "icon": icon_key,
            "effective_icon": eff_icon,
            "image": DEVICE_DIR + ICON_FILES[eff_icon],
            "os": "Saved override",
            "status": "saved_override",
            "is_self": False,
            "lan_device": False,
            "primary": in_primary,
            "tier": "primary" if in_primary else "other",
            "group": group_val or ("Primary" if in_primary else "Secondary"),
        })

    return {
        "mode": "live",
        "read_only": False,
        "aliases": aliases,
        "icons": icons,
        "primary": primary,
        "groups": groups,
        "available_icons": icons_catalog,
        "devices": rows,
    }


def save_device_settings(payload: Any) -> ValidatedDeviceSettings:
    """Validate and atomically save device overrides while preserving untouched keys."""
    validated = validate_device_settings(payload)
    path = devices_file_path()

    with _WRITE_LOCK:
        if path.is_symlink():
            raise DeviceSettingsConflictError("Refusing to write to a symlinked device configuration")

        merged: dict[str, Any] = {}
        if path.exists():
            if not path.is_file():
                raise DeviceSettingsConflictError("Device configuration target is not a regular file")
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise DeviceSettingsConflictError(
                    "Existing devices.local.json could not be parsed as JSON; fix it before saving"
                ) from exc
            if not isinstance(existing, dict):
                raise DeviceSettingsConflictError(
                    "Existing devices.local.json must contain a JSON object"
                )
            merged = dict(existing)

        merged["aliases"] = dict(validated.aliases)
        merged["icons"] = dict(validated.icons)
        merged["primary"] = list(validated.primary)
        merged["groups"] = dict(validated.groups)

        path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"

        fd, tmp_name = tempfile.mkstemp(prefix=".devices.local.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                if hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o600)
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
            if os.name == "posix":
                os.chmod(path, 0o600)
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        clear_devices_cache()

    return validated
