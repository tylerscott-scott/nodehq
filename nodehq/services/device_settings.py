"""Validated read/write management for local device display overrides (devices.local.json)."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nodehq.devices import clear_devices_cache, devices_file_path, local_devices
from nodehq.services.fleet import (
    DEVICE_DIR, DEVICE_KEY, ICON_FILES, environment_aliases, get_fleet_status,
    is_safe_image, normalize_device_key,
)

STATIC_DEVICES_DIR = Path(__file__).resolve().parent.parent / "static" / "devices"
MAX_ENTRIES = 200
MAX_KEY_LEN = 128
MAX_ALIAS_LEN = 64
MAX_GROUP_LEN = 32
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


def _revision(config: dict[str, Any]) -> str:
    snapshot = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(snapshot.encode()).hexdigest()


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


def _is_utf8_encodable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _is_safe_key_chars(key: str) -> bool:
    return bool(
        key
        and _is_utf8_encodable(key)
        and not _has_control_chars(key)
        and not any(c in key for c in ("/", "\\", ".."))
    )


def _is_safe_legacy_key(key: str) -> bool:
    return len(key) <= MAX_KEY_LEN and _is_safe_key_chars(key)


def _validate_key(
    raw: Any,
    field_name: str,
    legacy: set[str],
    *,
    allow_oversized: bool = False,
) -> str:
    if not isinstance(raw, str):
        raise DeviceSettingsValidationError(f"{field_name} keys must be strings")
    if ".." in raw or not _is_utf8_encodable(raw):
        raise DeviceSettingsValidationError(
            f"Invalid device key in {field_name}: use 1-{MAX_KEY_LEN} letters, digits, '.', '_' or '-'"
        )
    key = normalize_device_key(raw)
    # The setup wizard and NODEHQ_ALIASES can include OS hostnames such as
    # "Studio Mac" or DNS names over 128 chars. Grandfather safe existing
    # identifiers (and allow unchanged oversized mappings to round-trip),
    # never new arbitrary or oversized keys.
    if key in legacy and (_is_safe_key_chars(key) if allow_oversized else _is_safe_legacy_key(key)):
        return key
    if not key or len(key) > MAX_KEY_LEN or ".." in key or not DEVICE_KEY.fullmatch(key):
        raise DeviceSettingsValidationError(
            f"Invalid device key in {field_name}: use 1-{MAX_KEY_LEN} letters, digits, '.', '_' or '-'"
        )
    return key


def _validate_text(raw: Any, field_name: str, max_len: int, previous: str | None) -> str:
    if not isinstance(raw, str):
        raise DeviceSettingsValidationError(f"{field_name} values must be strings")
    if not _is_utf8_encodable(raw):
        raise DeviceSettingsValidationError(f"{field_name} contains invalid Unicode characters")
    if _has_control_chars(raw):
        raise DeviceSettingsValidationError(f"{field_name} cannot contain control characters")
    text = raw.strip()
    if not text:
        raise DeviceSettingsValidationError(f"{field_name} values cannot be empty")
    if len(text) > max_len and text != previous:
        raise DeviceSettingsValidationError(f"{field_name} values must be at most {max_len} characters")
    return text


def _preserved_hidden_icons(
    stored: dict[str, Any],
    old_icons: dict[str, str],
    icons: dict[str, str],
) -> dict[str, Any]:
    preserved: dict[str, Any] = {}
    existing_icons = stored.get("icons")
    if isinstance(existing_icons, dict):
        for raw_k, raw_v in existing_icons.items():
            norm_k = normalize_device_key(str(raw_k))
            if norm_k in old_icons or norm_k in icons:
                continue
            preserved[raw_k] = raw_v
    return preserved


def validate_device_settings(payload: Any, stored: dict[str, Any], managed_keys: set[str]) -> ValidatedDeviceSettings:
    """Validate and normalize a PUT /api/settings/devices payload."""
    if not isinstance(payload, dict):
        raise DeviceSettingsValidationError("Expected a JSON object")

    if set(payload) != {"aliases", "icons", "primary", "groups", "revision"}:
        raise DeviceSettingsValidationError("Expected aliases, icons, primary, groups and revision")
    if not isinstance(payload["revision"], str) or not payload["revision"]:
        raise DeviceSettingsValidationError("Missing configuration revision")
    if payload["revision"] != _revision(stored):
        raise DeviceSettingsConflictError("Settings changed. Reopen Device Settings before saving again.")

    old_aliases, old_icons, old_primary, old_groups = _clean_stored_overrides(stored)
    orig_icons_count = len(old_icons) + len(_preserved_hidden_icons(stored, old_icons, {}))
    legacy = (
        old_aliases.keys() | old_icons.keys() | old_groups.keys()
        | set(old_primary) | {normalize_device_key(k) for k in managed_keys}
    )
    raw_aliases = payload["aliases"]
    raw_icons = payload["icons"]
    raw_primary = payload["primary"]
    raw_groups = payload["groups"]

    if not isinstance(raw_aliases, dict):
        raise DeviceSettingsValidationError("aliases must be an object")
    if not isinstance(raw_icons, dict):
        raise DeviceSettingsValidationError("icons must be an object")
    if not isinstance(raw_primary, list):
        raise DeviceSettingsValidationError("primary must be an array")
    if not isinstance(raw_groups, dict):
        raise DeviceSettingsValidationError("groups must be an object")

    for section, prev_count in (
        (raw_aliases, len(old_aliases)),
        (raw_icons, orig_icons_count),
        (raw_primary, len(old_primary)),
        (raw_groups, len(old_groups)),
    ):
        if len(section) > max(MAX_ENTRIES, prev_count):
            raise DeviceSettingsValidationError(f"At most {MAX_ENTRIES} entries are allowed per section")

    aliases: dict[str, str] = {}
    for k, v in raw_aliases.items():
        norm = normalize_device_key(k) if isinstance(k, str) else ""
        unchanged = (
            norm in old_aliases
            and isinstance(v, str)
            and _is_utf8_encodable(v)
            and not _has_control_chars(v)
            and v.strip() == old_aliases[norm]
        )
        key = _validate_key(k, "aliases", legacy, allow_oversized=unchanged)
        aliases[key] = _validate_text(v, "aliases", MAX_ALIAS_LEN, old_aliases.get(key))

    if any(aliases.get(k) != old_aliases.get(k) for k in managed_keys):
        raise DeviceSettingsValidationError("Names managed by NODEHQ_ALIASES are read-only")

    valid_icons = allowed_icon_keys()
    icons: dict[str, str] = {}
    for k, v in raw_icons.items():
        norm = normalize_device_key(k) if isinstance(k, str) else ""
        unchanged = norm in old_icons and isinstance(v, str) and v == old_icons[norm]
        key = _validate_key(k, "icons", legacy, allow_oversized=unchanged)
        if not isinstance(v, str) or not _is_utf8_encodable(v):
            raise DeviceSettingsValidationError("icons values must be valid UTF-8 strings")
        if v == old_icons.get(key):
            icons[key] = v
            continue
        icon_key = v.strip().lower()
        if icon_key not in valid_icons:
            raise DeviceSettingsValidationError("Unsupported icon key")
        icons[key] = icon_key

    preserved_icons = _preserved_hidden_icons(stored, old_icons, icons)
    if len(icons) + len(preserved_icons) > max(MAX_ENTRIES, orig_icons_count):
        raise DeviceSettingsValidationError(f"At most {MAX_ENTRIES} entries are allowed per section")

    primary: list[str] = []
    seen_primary: set[str] = set()
    old_primary_set = set(old_primary)
    for item in raw_primary:
        norm = normalize_device_key(item) if isinstance(item, str) else ""
        key = _validate_key(item, "primary", legacy, allow_oversized=norm in old_primary_set)
        if key not in seen_primary:
            seen_primary.add(key)
            primary.append(key)

    groups: dict[str, str] = {}
    for k, v in raw_groups.items():
        norm = normalize_device_key(k) if isinstance(k, str) else ""
        unchanged = (
            norm in old_groups
            and isinstance(v, str)
            and _is_utf8_encodable(v)
            and not _has_control_chars(v)
            and v.strip() == old_groups[norm]
        )
        key = _validate_key(k, "groups", legacy, allow_oversized=unchanged)
        groups[key] = _validate_text(v, "groups", MAX_GROUP_LEN, old_groups.get(key))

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
            key, val = normalize_device_key(str(k)), str(v).strip()
            if key and val:
                aliases[key] = val

    icons: dict[str, str] = {}
    if isinstance(raw.get("icons"), dict):
        valid = allowed_icon_keys()
        for k, v in raw["icons"].items():
            key = normalize_device_key(str(k))
            if not key or not isinstance(v, str):
                continue
            if v.strip().lower() in valid:
                icons[key] = v.strip().lower()
            elif is_safe_image(v):
                # Filename overrides can round-trip but cannot be introduced
                # through the API. Never return arbitrary filesystem paths.
                icons[key] = v.strip()

    primary: list[str] = []
    seen: set[str] = set()
    if isinstance(raw.get("primary"), list):
        for item in raw["primary"]:
            key = normalize_device_key(str(item))
            if key and key not in seen:
                seen.add(key)
                primary.append(key)

    groups: dict[str, str] = {}
    if isinstance(raw.get("groups"), dict):
        for k, v in raw["groups"].items():
            key, val = normalize_device_key(str(k)), str(v).strip()
            if key and val:
                groups[key] = val

    return aliases, icons, primary, groups


def get_device_settings(
    *,
    demo: bool = False,
    windows_hostname: str = "Windows PC",
    wol_allowlist: tuple[tuple[str, str], ...] | None = None,
) -> dict[str, Any]:
    """Build the Settings Screen payload without exposing secrets or host paths."""
    stored = {} if demo else local_devices()
    managed = {} if demo else environment_aliases()
    aliases, icons, primary, groups = _clean_stored_overrides(stored)
    known = aliases.keys() | icons.keys() | groups.keys() | set(primary) | managed.keys()
    fleet = get_fleet_status(
        demo=demo, settings_config=stored, windows_hostname=windows_hostname, wol_allowlist=wol_allowlist,
    )

    rows: list[dict[str, Any]] = []
    for dev in fleet["devices"]:
        key = dev.get("settings_key", dev["id"])
        keys = dev.get("override_keys", [])
        known.difference_update(keys)
        alias = next((aliases[k] for k in keys if k in aliases), "")
        icon = next((icons[k] for k in keys if k in icons), "")
        automatic = dev.get("automatic_image", dev["image"])
        auto_icon = _normalize_icon_key(automatic) or automatic.removeprefix(DEVICE_DIR)
        rows.append({
            "key": key,
            "override_keys": keys,
            "id": dev["id"],
            "hostname": dev["hostname"],
            "name": dev["name"],
            "alias": dev["name"] if dev.get("alias_read_only") else alias,
            "alias_read_only": bool(dev.get("alias_read_only")),
            "icon": icon,
            "automatic_icon": auto_icon,
            "automatic_image": automatic,
            "effective_icon": _normalize_icon_key(dev["image"]) or icon or auto_icon,
            "image": dev["image"],
            "os": dev["os"],
            "status": dev["status"],
            "is_self": bool(dev.get("is_self")),
            "lan_device": bool(dev.get("lan_device")),
            "primary": dev["tier"] == "primary",
            "tier": dev["tier"],
            "group": dev["group"],
        })

    # Saved overrides stay editable even when discovery is unavailable.
    for key in sorted(known):
        icon = icons.get(key, "")
        group = groups.get(key, "")
        is_primary = group.lower() not in {"secondary", "other"} if group else key in primary
        alias = managed.get(key) or aliases.get(key, "")
        rows.append({
            "key": key, "override_keys": [key], "id": key, "hostname": key,
            "name": alias or key, "alias": alias, "alias_read_only": key in managed,
            "overrides_disabled": not _is_safe_legacy_key(key),
            "icon": icon, "effective_icon": _normalize_icon_key(icon) or icon or "linux",
            "image": DEVICE_DIR + ICON_FILES.get(icon, icon or ICON_FILES["linux"]),
            "automatic_icon": "linux", "automatic_image": DEVICE_DIR + ICON_FILES["linux"],
            "os": "Saved override", "status": "saved_override",
            "is_self": False, "lan_device": False,
            "primary": is_primary, "tier": "primary" if is_primary else "other",
            "group": group or ("Primary" if is_primary else "Secondary"),
        })

    return {
        "mode": "demo" if demo else "live",
        "read_only": demo,
        "revision": None if demo else _revision(stored),
        "aliases": aliases,
        "icons": icons,
        "primary": [row["key"] for row in rows if row["primary"]] if demo else primary,
        "groups": groups,
        "available_icons": available_icons(),
        "devices": rows,
    }


def save_device_settings(payload: Any) -> ValidatedDeviceSettings:
    """Validate and atomically save device overrides while preserving untouched keys."""
    path = devices_file_path()

    # Check alternate hostnames and IDs too. Keep discovery outside the lock,
    # then compare the revision against the actual file inside the lock.
    managed_keys = set(environment_aliases())
    if managed_keys:
        config = local_devices() if not path.is_symlink() and path.is_file() else {}
        fleet = get_fleet_status(settings_config=config, wol_allowlist=())
        for device in fleet["devices"]:
            if device["alias_read_only"]:
                managed_keys.update(device["override_keys"])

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

        _, old_icons, _, _ = _clean_stored_overrides(merged)
        validated = validate_device_settings(payload, merged, managed_keys)
        merged["aliases"] = dict(validated.aliases)
        icons_out: dict[str, Any] = dict(validated.icons)
        # Preserve unrecognized existing icon mappings server-side when untouched.
        icons_out.update(_preserved_hidden_icons(merged, old_icons, validated.icons))
        merged["icons"] = icons_out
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
