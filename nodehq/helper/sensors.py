"""Read-only pressure, swap and temperature sources. psutil is optional."""

from __future__ import annotations

import re
import sys
from typing import Any

from nodehq.hardware_commands import diagnostic
from nodehq.helper.readings import CHIP, STATES, number


PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
VM_STAT_LINE_RE = re.compile(r"^([^:]+):\s+(\d+)\.?$")
MEM_PRESSURE_FREE_RE = re.compile(r"System-wide memory free percentage:\s*(\d+(?:\.\d+)?)%")


def parse_vm_stat(text: str) -> dict[str, Any]:
    """Parse macOS vm_stat output into GB breakdown without root."""
    page_size = 16384
    m_ps = PAGE_SIZE_RE.search(text)
    if m_ps:
        page_size = int(m_ps.group(1))

    pages: dict[str, int] = {}
    for raw in text.splitlines():
        m = VM_STAT_LINE_RE.match(raw.strip())
        if m:
            pages[m.group(1).strip().lower()] = int(m.group(2))

    def gb(key: str) -> float:
        return round((pages.get(key, 0) * page_size) / (1024.0**3), 2)

    active = gb("pages active")
    wired = gb("pages wired down")
    compressed = gb("pages occupied by compressor")
    free = gb("pages free")
    inactive = gb("pages inactive")
    used = round(active + wired + compressed, 2)
    return {
        "page_size_bytes": page_size,
        "active_gb": active,
        "wired_gb": wired,
        "compressed_gb": compressed,
        "free_gb": free,
        "inactive_gb": inactive,
        "used_gb": used,
    }


def _pressure(free: float | None) -> str | None:
    if free is None:
        return None
    return "critical" if free < 5 else "warn" if free < 15 else "normal"


def parse_memory_pressure(text: str) -> dict[str, Any]:
    match = MEM_PRESSURE_FREE_RE.search(text)
    free = number(match[1]) if match else None
    label = re.search(r"(?im)^(?:(?:system-wide )?memory pressure(?: level)?[:=]\s*)?(normal|warn(?:ing)?|critical)\s*$", text)
    level = label[1].lower().replace("warning", "warn") if label else _pressure(free)
    return {"free_pct": free, "level": level}


def mac_memory() -> dict[str, Any]:
    # This sysctl returns dispatch flags, not the kernel's internal enum.
    level = {"1": "normal", "2": "warn", "4": "critical"}.get(diagnostic("pressure"))
    info = parse_memory_pressure(diagnostic("memory"))
    if not level and not info["level"]:
        raw = diagnostic("vm")
        if all(key in raw for key in ("Pages free:", "Pages inactive:", "Pages active:", "Pages wired down:")):
            vm = parse_vm_stat(raw)
            available = vm["free_gb"] + vm["inactive_gb"]
            total = vm["used_gb"] + available
            if total > 0:
                info["free_pct"] = round(100 * available / total, 1)
                info["level"] = _pressure(info["free_pct"])
    return {"memory_pressure_level": level or info["level"], "memory_pressure_free_pct": info["free_pct"]}


def parse_swapusage(text: str) -> dict[str, float | None]:
    empty = {"total_gb": None, "used_gb": None, "free_gb": None}
    fields = re.findall(r"\b(total|used|free)\s*=\s*([0-9]+(?:\.[0-9]+)?)([KMG])\b", text.lower(), re.I)
    values = {key + "_gb": float(value) / 1024 ** "gmk".index(unit) for key, value, unit in fields}
    if (values.keys() != empty.keys() or len(fields) != 3
            or any(number(v, 2**20) is None or v > values["total_gb"] for v in values.values())):
        return empty
    return values


def swap() -> dict[str, Any]:
    if sys.platform == "darwin":
        values = parse_swapusage(diagnostic("swap"))
        used, total = values["used_gb"], values["total_gb"]
    else:
        try:
            import psutil

            usage = psutil.swap_memory()
        except (ImportError, AttributeError, OSError, NotImplementedError):
            return {}
        used, total = (number(value, 2**50) for value in (usage.used, usage.total))
        if used is not None and total is not None:
            used, total = used / 2**30, total / 2**30
    if used is None or total is None or used > total:
        return {}
    return {"swap_used_gb": round(used, 3), "swap_total_gb": round(total, 3),
            "swap_percent": round(100 * used / total, 1) if total else 0.0}


def parse_thermal_state(text: str) -> str | None:
    match = re.search(
        r"(?im)^\s*(?:thermal[_ ](?:state|pressure|level|warning[_ ]level)\s*[:=]\s*)?"
        r"(nominal|fair|serious|critical|[0-3])\s*$", text,
    )
    if not match:
        return None
    value = match[1].lower()
    return STATES["thermal_state"][int(value)] if value.isdigit() else value


def mac_thermal() -> dict[str, Any]:
    # A log saying "No thermal warning ... recorded" is not a current state.
    state = parse_thermal_state(diagnostic("thermal")) or parse_thermal_state(diagnostic("state"))
    return {"thermal_state": state}


def mac_chip() -> dict[str, Any]:
    chip = diagnostic("chip")
    return {"chip": chip, "gpu_memory_type": "unified"} if CHIP.fullmatch(chip) else {}


def temperatures() -> dict[str, Any]:
    result: dict[str, Any] = {}
    if sys.platform == "darwin":
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*°?C", diagnostic("temperature", timeout=0.45), re.I)
        if match:
            result["cpu_temp_c"] = number(match[1], 150)
    try:
        import psutil

        groups = psutil.sensors_temperatures()
    except (ImportError, AttributeError, OSError, NotImplementedError):
        return result
    for group, sensors in groups.items():
        for sensor in sensors:
            value = number(sensor.current, 150)
            if value is None:
                continue
            name = (group + " " + (sensor.label or "")).lower()
            if re.search(r"gpu|nvidia|nvme|drivetemp|radeon", name):
                continue
            if re.search(r"coretemp|k10temp|zenpower|cpu|soc|package|tctl|tdie", name):
                key = "cpu_temp_c"
            elif re.search(r"system|board|acpitz|ambient|chassis", name):
                key = "system_temp_c"
            else:
                continue
            result[key] = max(result.get(key) or 0, round(value, 1))
    return result
