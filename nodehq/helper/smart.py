"""Best-effort disk health. Keep identifiers, serials and raw diagnostics local."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from nodehq.hardware_commands import DISK_NAME, diagnostic

TTL = 600
BLOCK = Path("/sys/block")
WARNING = re.compile(
    r"Unidentified disk (?:warning|failing)|"
    rf"(?:Disk [1-9][0-9]?|disk[0-9]{{1,3}}|{DISK_NAME.pattern}) (?:warning|failing|offline|blocked)"
)
_lock = threading.Lock()
_expires = 0.0
_wall_expires = 0.0
_cached: dict[str, Any] = {}


def _summary(rows: list[tuple[str, str]]) -> dict[str, Any]:
    warnings = [f"{name} {state}" for name, state in rows if state in ("warning", "offline", "blocked", "failing")]
    warnings.sort(key=lambda message: not message.endswith(" failing"))
    status = "unknown"
    if warnings:
        status = "failing" if warnings[0].endswith(" failing") else "warning"
    elif any(state == "healthy" for _, state in rows):
        status = "healthy"
    return {"smart_status": status, "smart_warnings": warnings[:8]}


def parse_diskutil(text: str) -> dict[str, Any]:
    # A partition may repeat the whole disk's SMART status. Resolve each
    # record independently, regardless of the order of its fields.
    disks: dict[str, str] = {}
    states = {"verified": "healthy", "warning": "warning", "failing": "failing"}
    severity = {"healthy": 1, "warning": 2, "failing": 3}
    for record in re.split(r"(?m)(?=^[ \t]*Device Identifier:)", text):
        fields = {}
        for line in record.splitlines():
            key, _, value = line.strip().partition(":")
            fields[key] = value.strip()
        identifier = fields.get("Device Identifier", "")
        if not re.fullmatch(r"disk[0-9]{1,3}", identifier):
            identifier = fields.get("Part of Whole", "")
        if not re.fullmatch(r"disk[0-9]{1,3}", identifier):
            identifier = "Unidentified disk"
        for key in ("SMART Status", "S.M.A.R.T. Status"):
            state = states.get(fields.get(key, "").lower())
            if state and severity[state] > severity.get(disks.get(identifier, ""), 0):
                disks[identifier] = state
    return _summary(list(disks.items()))


def parse_smartctl(text: str) -> str:
    try:
        data = json.loads(text)
        passed = data["smart_status"]["passed"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return "unknown"
    if passed is False:
        return "failing"
    if passed is True:
        return "healthy"
    return "unknown"


def _linux() -> dict[str, Any]:
    deadline = time.monotonic() + 1.8
    rows = []
    for path in sorted(p for p in BLOCK.iterdir() if DISK_NAME.fullmatch(p.name))[:32]:
        state = "unknown"
        remaining = deadline - time.monotonic()
        if remaining > 0 and os.access("/dev/" + path.name, os.R_OK):
            state = parse_smartctl(diagnostic("smart", disk=path.name, timeout=min(0.55, remaining)))
        if state == "unknown":
            try:
                device = (path / "device/state").read_text(encoding="ascii").strip()
            except (OSError, ValueError):
                continue
            # A running device has not necessarily passed a SMART check.
            if device in ("offline", "blocked"):
                state = device
        rows.append((path.name, state))
    return _summary(rows)


def _probe() -> dict[str, Any]:
    if sys.platform == "darwin":
        return parse_diskutil(diagnostic("disk", timeout=1.8))
    if sys.platform.startswith("linux"):
        return _linux()
    if sys.platform == "win32":
        # WMI enumeration order has no relationship to Windows disk numbers.
        flags = {line.strip().lower() for line in diagnostic("predict", timeout=1.8).splitlines() if line.strip()}
        if "true" in flags:
            return _summary([("Unidentified disk", "failing")])
        if flags == {"false"}:
            return _summary([("Unidentified disk", "healthy")])
    return _summary([])


def collect_smart() -> dict[str, Any]:
    """Only the single SMART worker probes. Cache unavailable results too."""
    global _cached, _expires, _wall_expires
    if not _lock.acquire(blocking=False):
        return _summary([])
    try:
        mono, wall = time.monotonic(), time.time()
        if mono >= _expires or wall >= _wall_expires:
            try:
                _cached = _probe()
            except (OSError, ValueError):
                _cached = _summary([])
            _expires, _wall_expires = mono + TTL, wall + TTL
            if time.monotonic() >= _expires or time.time() >= _wall_expires:
                return _summary([])
        return {**_cached, "smart_warnings": list(_cached["smart_warnings"])}
    finally:
        _lock.release()
