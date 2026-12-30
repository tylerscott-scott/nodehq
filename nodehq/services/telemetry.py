from __future__ import annotations

import platform
import re
import subprocess
from typing import Any

from nodehq.helper import metrics
from nodehq.services.metrics_history import Point, counter_point

PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
VM_STAT_LINE_RE = re.compile(r"^([^:]+):\s+(\d+)\.?$")
MEM_PRESSURE_FREE_RE = re.compile(r"System-wide memory free percentage:\s*(\d+(?:\.\d+)?)%")
SWAP_RE = re.compile(
    r"total\s*=\s*([\d.]+)([MGK])\s+used\s*=\s*([\d.]+)([MGK])\s+free\s*=\s*([\d.]+)([MGK])",
    re.IGNORECASE,
)
TOP_CPU_RE = re.compile(
    r"CPU usage:\s*([\d.]+)%\s*user,\s*([\d.]+)%\s*sys,\s*([\d.]+)%\s*idle",
    re.IGNORECASE,
)


def _to_gb(val: float, unit: str) -> float:
    u = unit.upper()
    if u == "G":
        return val
    if u == "M":
        return val / 1024.0
    if u == "K":
        return val / (1024.0 * 1024.0)
    return val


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


def parse_memory_pressure(text: str) -> dict[str, Any]:
    """Parse macOS memory_pressure output."""
    free_pct: float | None = None
    m = MEM_PRESSURE_FREE_RE.search(text)
    if m:
        free_pct = float(m.group(1))
    level = "normal"
    low = text.lower()
    if "critical" in low:
        level = "critical"
    elif "warn" in low:
        level = "warn"
    return {"free_pct": free_pct, "level": level}


def parse_swapusage(text: str) -> dict[str, float | None]:
    """Parse macOS sysctl vm.swapusage output."""
    m = SWAP_RE.search(text)
    if not m:
        return {"total_gb": None, "used_gb": None, "free_gb": None}
    total_gb = round(_to_gb(float(m.group(1)), m.group(2)), 2)
    used_gb = round(_to_gb(float(m.group(3)), m.group(4)), 2)
    free_gb = round(_to_gb(float(m.group(5)), m.group(6)), 2)
    return {"total_gb": total_gb, "used_gb": used_gb, "free_gb": free_gb}


def parse_top_cpu(text: str) -> dict[str, float | None]:
    """Parse macOS top -l 1 -n 0 CPU usage line."""
    m = TOP_CPU_RE.search(text)
    if not m:
        return {"user_pct": None, "sys_pct": None, "idle_pct": None, "used_pct": None}
    user_p = float(m.group(1))
    sys_p = float(m.group(2))
    idle_p = float(m.group(3))
    return {
        "user_pct": round(user_p, 1),
        "sys_pct": round(sys_p, 1),
        "idle_pct": round(idle_p, 1),
        "used_pct": round(min(100.0, user_p + sys_p), 1),
    }


def _run_cmd(argv: list[str], timeout: float = 2.0) -> str | None:
    try:
        proc = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return None


def collect_host_stats() -> Point:
    """Live view counters work independently of the optional Local AI endpoint."""
    return counter_point(metrics.collect())


def collect_host_telemetry() -> dict[str, Any]:
    """Collect honest non-root host telemetry. Never fabricates GPU/ANE utilization."""
    sys_name = platform.system()
    arch = platform.machine()
    host_label = f"{sys_name} · {arch}"

    if sys_name == "Darwin":
        memsize_out = _run_cmd(["sysctl", "-n", "hw.memsize"])
        vm_out = _run_cmd(["vm_stat"])
        mp_out = _run_cmd(["memory_pressure"])
        swap_out = _run_cmd(["sysctl", "vm.swapusage"])
        top_out = _run_cmd(["top", "-l", "1", "-n", "0", "-stats", "cpu,mem"])

        total_gb = round(int(memsize_out.strip()) / (1024.0**3), 1) if memsize_out and memsize_out.strip().isdigit() else None
        vm_info = parse_vm_stat(vm_out) if vm_out else {}
        mp_info = parse_memory_pressure(mp_out) if mp_out else {"free_pct": None, "level": "unknown"}
        swap_info = parse_swapusage(swap_out) if swap_out else {"total_gb": None, "used_gb": None, "free_gb": None}
        cpu_info = parse_top_cpu(top_out) if top_out else {"used_pct": None}

        used_gb = vm_info.get("used_gb")
        mem_pct = round((used_gb / total_gb) * 100.0, 1) if (used_gb is not None and total_gb) else None

        return {
            "source": "live",
            **metrics.collect_network(),
            "host": f"macOS · {arch}",
            "unified_mem_used_gb": used_gb,
            "unified_mem_total_gb": total_gb,
            "unified_mem_pct": mem_pct,
            "memory_pressure_level": mp_info.get("level"),
            "memory_pressure_free_pct": mp_info.get("free_pct"),
            "swap_used_gb": swap_info.get("used_gb"),
            "cpu_load_pct": cpu_info.get("used_pct"),
            "gpu_load_pct": None,
            "gpu_status": "Requires sudo powermetrics",
            "ane_status": "Requires sudo powermetrics",
            "metal_active": None,
        }

    # Linux / non-macOS host fallback via /proc/meminfo (read-only, no sudo)
    used_gb = None
    total_gb = None
    mem_pct = None
    try:
        meminfo: dict[str, int] = {}
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split(":")
                if len(parts) == 2:
                    num = parts[1].strip().split()[0]
                    if num.isdigit():
                        meminfo[parts[0].strip()] = int(num)
        if "MemTotal" in meminfo and "MemAvailable" in meminfo:
            total_gb = round(meminfo["MemTotal"] / (1024.0 * 1024.0), 1)
            used_gb = round((meminfo["MemTotal"] - meminfo["MemAvailable"]) / (1024.0 * 1024.0), 1)
            mem_pct = round((used_gb / total_gb) * 100.0, 1) if total_gb else None
    except OSError:
        pass

    return {
        "source": "live",
        **metrics.collect_network(),
        "host": host_label,
        "unified_mem_used_gb": used_gb,
        "unified_mem_total_gb": total_gb,
        "unified_mem_pct": mem_pct,
        "memory_pressure_level": "normal" if mem_pct is not None and mem_pct < 80 else "warn",
        "memory_pressure_free_pct": round(100.0 - mem_pct, 1) if mem_pct is not None else None,
        "swap_used_gb": None,
        "cpu_load_pct": None,
        "gpu_load_pct": None,
        "gpu_status": "Requires sudo powermetrics",
        "ane_status": "Requires sudo powermetrics",
        "metal_active": False,
    }
