"""Cross-platform Windows PC telemetry collector for NodeHQ.

Stdlib-first collector with:
- Injectable Providers for offline unit testing (psutil optional)
- Zero shell=True calls, zero admin/UAC required
- Fix for duplicate "top_processes: provider unavailable" warning
- Clearly labeled Demo snapshot mode for box/preview runs
"""

from __future__ import annotations

import math
import os
import platform
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from nodehq.services.updates import demo_updates

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore[assignment]

SCHEMA_VERSION = 1
DEFAULT_HOSTNAME = "Windows-PC"
TOP_PROCESS_LIMIT = 5

DEGRADE_CPU_PERCENT = 90.0
DEGRADE_MEMORY_PERCENT = 90.0
DEGRADE_DISK_PERCENT = 90.0

_GIB = 1024**3
_MIB = 1024**2

MetricProvider = Callable[[], Any]


@dataclass(frozen=True)
class Providers:
    hostname: MetricProvider | None = None
    os_version: MetricProvider | None = None
    uptime_seconds: MetricProvider | None = None
    cpu_percent: MetricProvider | None = None
    cpu_count: MetricProvider | None = None
    memory: MetricProvider | None = None
    disk: MetricProvider | None = None
    processes: MetricProvider | None = None


def build_default_providers() -> Providers:
    if psutil is None:
        return Providers(
            hostname=platform.node,
            os_version=platform.platform,
        )

    def _uptime() -> float:
        return max(0.0, time.time() - psutil.boot_time())

    def _cpu_percent() -> float:
        return psutil.cpu_percent(interval=None)

    def _memory() -> tuple[float, float]:
        vm = psutil.virtual_memory()
        return (vm.used / _GIB, vm.total / _GIB)

    def _disk() -> tuple[float, float]:
        usage = psutil.disk_usage(os.path.abspath(os.sep))
        return (usage.free / _GIB, usage.total / _GIB)

    def _processes() -> list[MetricProvider]:
        readers: list[MetricProvider] = []
        for proc in psutil.process_iter():
            readers.append(
                lambda proc=proc: {
                    "pid": proc.pid,
                    "name": proc.name(),
                    "cpu_percent": proc.cpu_percent(None),
                    "memory_mb": proc.memory_info().rss / _MIB,
                }
            )
        return readers

    return Providers(
        hostname=platform.node,
        os_version=platform.platform,
        uptime_seconds=_uptime,
        cpu_percent=_cpu_percent,
        cpu_count=lambda: psutil.cpu_count(logical=True),
        memory=_memory,
        disk=_disk,
        processes=_processes,
    )


def _read(provider: MetricProvider | None, key: str, warnings: list[str]) -> Any:
    if provider is None:
        warnings.append(f"{key}: provider unavailable")
        return None
    try:
        return provider()
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"{key}: {type(exc).__name__}: {exc}")
        return None


def _as_float(value: Any, key: str, warnings: list[str]) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        warnings.append(f"{key}: not a number ({value!r})")
        return None
    if not math.isfinite(number):
        warnings.append(f"{key}: not a finite number ({value!r})")
        return None
    return number


def _rounded(number: float | None, ndigits: int) -> float | None:
    return None if number is None else round(number, ndigits)


def _percent(part: Any, total: Any, key: str, warnings: list[str]) -> float | None:
    part_f = _as_float(part, key, warnings)
    total_f = _as_float(total, key, warnings)
    if part_f is None or total_f is None:
        return None
    if total_f <= 0:
        warnings.append(f"{key}: total is zero or negative; percent not computed")
        return None
    return round((part_f / total_f) * 100.0, 1)


def _used_percent(total: Any, free: Any, key: str, warnings: list[str]) -> float | None:
    total_f = _as_float(total, key, warnings)
    free_f = _as_float(free, key, warnings)
    if total_f is None or free_f is None:
        return None
    if total_f <= 0:
        warnings.append(f"{key}: total is zero or negative; percent not computed")
        return None
    return round(((total_f - free_f) / total_f) * 100.0, 1)


def _collect_processes(raw: Any, warnings: list[str]) -> list[dict[str, Any]]:
    """Normalize, sort (CPU desc, then RAM desc), and cap top processes.

    Note: when providers.processes is None, _read() already recorded
    'top_processes: provider unavailable', so raw is None returns [] without
    emitting a duplicate warning.
    """
    entries: list[dict[str, Any]] = []
    if raw is None:
        return entries
    for item in raw:
        try:
            if callable(item):
                item = item()
            pid = int(item["pid"])
            name = str(item["name"])
            if pid < 0:
                raise ValueError(f"negative pid {pid}")
            cpu = _as_float(item.get("cpu_percent"), f"top_processes pid {pid}", warnings)
            mem = _as_float(item.get("memory_mb"), f"top_processes pid {pid}", warnings)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"top_processes: skipped one process ({type(exc).__name__}: {exc})")
            continue
        entries.append(
            {
                "pid": pid,
                "name": name,
                "cpu_percent": _rounded(cpu, 1),
                "memory_mb": _rounded(mem, 1),
            }
        )
    entries.sort(key=lambda proc: (-(proc["cpu_percent"] or 0.0), -(proc["memory_mb"] or 0.0)))
    return entries[:TOP_PROCESS_LIMIT]


def collect_telemetry(
    providers: Providers | None = None,
    *,
    now: Callable[[], datetime] | None = None,
    thresholds: Mapping[str, float] | None = None,
    default_hostname: str = DEFAULT_HOSTNAME,
) -> dict[str, Any]:
    """Collect one Windows PC telemetry snapshot. Never raises."""
    providers = providers or build_default_providers()
    warnings: list[str] = []

    hostname = _read(providers.hostname, "hostname", warnings)
    if hostname is None and providers.hostname is None:
        hostname = default_hostname
    elif isinstance(hostname, str):
        hostname = hostname.strip() or None

    os_version = _read(providers.os_version, "os_version", warnings)
    if os_version is not None:
        os_version = str(os_version)

    uptime = _as_float(
        _read(providers.uptime_seconds, "uptime_seconds", warnings),
        "uptime_seconds",
        warnings,
    )
    if uptime is not None:
        uptime = max(0, int(round(uptime)))

    cpu = _as_float(
        _read(providers.cpu_percent, "cpu_percent", warnings),
        "cpu_percent",
        warnings,
    )
    cpu_percent = _rounded(cpu, 1)

    cpu_count_raw = _as_float(
        _read(providers.cpu_count, "cpu_count", warnings),
        "cpu_count",
        warnings,
    )
    cpu_count = None if cpu_count_raw is None else int(round(cpu_count_raw))

    memory_pair = _read(providers.memory, "memory", warnings)
    if isinstance(memory_pair, (tuple, list)) and len(memory_pair) == 2:
        memory_used, memory_total = memory_pair
    else:
        if memory_pair is not None:
            warnings.append("memory: provider did not return (used, total)")
        memory_used = memory_total = None
    memory_used_gb = _rounded(_as_float(memory_used, "memory_used_gb", warnings), 2)
    memory_total_gb = _rounded(_as_float(memory_total, "memory_total_gb", warnings), 2)
    memory_percent = _percent(memory_used, memory_total, "memory_percent", warnings)

    disk_pair = _read(providers.disk, "disk", warnings)
    if isinstance(disk_pair, (tuple, list)) and len(disk_pair) == 2:
        disk_free, disk_total = disk_pair
    else:
        if disk_pair is not None:
            warnings.append("disk: provider did not return (free, total)")
        disk_free = disk_total = None
    disk_free_gb = _rounded(_as_float(disk_free, "disk_free_gb", warnings), 2)
    disk_total_gb = _rounded(_as_float(disk_total, "disk_total_gb", warnings), 2)
    disk_percent = _used_percent(disk_total, disk_free, "disk_percent", warnings)

    top_processes = _collect_processes(
        _read(providers.processes, "top_processes", warnings),
        warnings,
    )

    now_fn = now or (lambda: datetime.now(timezone.utc))
    try:
        stamp = now_fn()
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"collected_at: {type(exc).__name__}: {exc}")
        stamp = datetime.now(timezone.utc)

    thresholds = thresholds or {}
    checks = (
        ("cpu_percent", cpu_percent, thresholds.get("cpu_percent", DEGRADE_CPU_PERCENT)),
        ("memory_percent", memory_percent, thresholds.get("memory_percent", DEGRADE_MEMORY_PERCENT)),
        ("disk_percent", disk_percent, thresholds.get("disk_percent", DEGRADE_DISK_PERCENT)),
    )

    core_metrics = (uptime, cpu_percent, cpu_count, memory_total_gb, disk_total_gb)
    if all(v is None for v in core_metrics):
        status = "offline"
    elif any(val is not None and val > limit for _name, val, limit in checks):
        status = "degraded"
    else:
        status = "online"

    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "live",
        "hostname": hostname,
        "os_version": os_version,
        "status": status,
        "uptime_seconds": uptime,
        "cpu_percent": cpu_percent,
        "cpu_count": cpu_count,
        "memory_used_gb": memory_used_gb,
        "memory_total_gb": memory_total_gb,
        "memory_percent": memory_percent,
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
        "disk_percent": disk_percent,
        "top_processes": top_processes,
        "warnings": warnings,
        "collected_at_iso": stamp.isoformat(),
    }


def get_windows_telemetry(demo: bool = False, hostname: str = DEFAULT_HOSTNAME) -> dict[str, Any]:
    """Return clearly labeled Demo Windows telemetry or live collector snapshot."""
    if demo:
        # Never echo a configured private hostname in demo responses.
        safe_hostname = DEFAULT_HOSTNAME
        updates = demo_updates("windows-pc")
        now = time.time()
        wave = math.sin(now / 9.0)
        demo_providers = Providers(
            hostname=lambda: safe_hostname,
            os_version=lambda: "Windows 11",
            uptime_seconds=lambda: updates["uptime_seconds"],
            cpu_percent=lambda: round(21.4 + 4.5 * wave, 1),
            cpu_count=lambda: 16,
            memory=lambda: (round(12.6 + 0.5 * abs(wave), 2), 32.0),
            disk=lambda: (418.4, 1000.0),
            processes=lambda: [
                {"pid": 4120, "name": "Code.exe", "cpu_percent": 6.4, "memory_mb": 940.2},
                {"pid": 2884, "name": "dockerd.exe", "cpu_percent": 4.1, "memory_mb": 612.8},
                {"pid": 1912, "name": "tailscaled.exe", "cpu_percent": 1.2, "memory_mb": 148.5},
                {"pid": 5210, "name": "python.exe", "cpu_percent": 3.8, "memory_mb": 420.0},
            ],
        )
        snap = collect_telemetry(demo_providers, default_hostname=safe_hostname)
        snap.update(mode="demo", platform="Windows", source_host=safe_hostname, updates=updates)
        snap["telemetry_label"] = "Demo"
        return snap

    snap = collect_telemetry(default_hostname="Unknown host")
    snap.update(platform=platform.system(), source_host=snap["hostname"])
    snap["telemetry_label"] = "Live"
    return snap
