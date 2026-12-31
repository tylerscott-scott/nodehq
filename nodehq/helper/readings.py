"""Shared limits for native readings and untrusted helper responses."""

from __future__ import annotations

import math
import re
from typing import Any

from nodehq.helper.smart import WARNING

CHIP = re.compile(r"Apple M[1-9][0-9]?(?: Pro| Max| Ultra)?")
LIMITS = {
    "memory_pressure_free_pct": 100, "swap_percent": 100,
    "swap_used_gb": 2**20, "swap_total_gb": 2**20,
    "cpu_temp_c": 150, "system_temp_c": 150, "gpu_temp_c": 150,
    "vram_used_mb": 2**22, "vram_total_mb": 2**22,
}
STATES = {
    "memory_pressure_level": ("normal", "warn", "critical"),
    "thermal_state": ("nominal", "fair", "serious", "critical"),
    "gpu_memory_type": ("dedicated", "unified"),
}
FIELDS = {*LIMITS, *STATES, "chip", "smart_status", "smart_warnings"}


def number(raw: object, maximum: int = 100) -> float | None:
    if type(raw) not in (float, int, str):
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and 0 <= value <= maximum else None


def empty_health() -> dict[str, Any]:
    return dict.fromkeys(FIELDS) | {"smart_status": "unknown", "smart_warnings": []}


def validate_health(data: dict[str, Any]) -> dict[str, Any]:
    for key, limit in LIMITS.items():
        value = data[key]
        if value is not None and (type(value) not in (float, int) or number(value, limit) is None):
            raise ValueError
    for key, options in STATES.items():
        if data[key] is not None and data[key] not in options:
            raise ValueError
    chip = data["chip"]
    if chip is not None and (not isinstance(chip, str) or not CHIP.fullmatch(chip)):
        raise ValueError
    for metric, unit in (("swap", "gb"), ("vram", "mb")):
        used, total = data[f"{metric}_used_{unit}"], data[f"{metric}_total_{unit}"]
        if total is not None and used is not None and used > total:
            raise ValueError
    status, warnings = data["smart_status"], data["smart_warnings"]
    if (status not in ("healthy", "warning", "failing", "unknown")
            or not isinstance(warnings, list) or len(warnings) > 8
            or any(not isinstance(w, str) or not WARNING.fullmatch(w) for w in warnings)
            or bool(warnings) != (status in ("warning", "failing"))
            or any(w.endswith(" failing") for w in warnings) != (status == "failing")):
        raise ValueError
    return {key: data[key] for key in FIELDS}
