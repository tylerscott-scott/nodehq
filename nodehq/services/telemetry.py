"""Dashboard projection of the same bounded readings used by paired devices."""

from __future__ import annotations

import math
import platform
import re
import secrets
import threading
import time
from typing import Any

from nodehq.services.updates import demo_updates
from nodehq.helper import metrics
from nodehq.services.metrics_history import Point, counter_point
from nodehq.helper.readings import FIELDS, empty_health
from nodehq.helper.sensors import parse_memory_pressure, parse_swapusage, parse_vm_stat

__all__ = ["parse_memory_pressure", "parse_swapusage", "parse_vm_stat", "parse_top_cpu",
           "collect_host_telemetry", "collect_host_stats", "HostReadings", "demo_hardware"]

TOP_CPU_RE = re.compile(
    r"CPU usage:\s*([\d.]+)%\s*user,\s*([\d.]+)%\s*sys,\s*([\d.]+)%\s*idle",
    re.IGNORECASE,
)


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


def collect_host_stats() -> Point:
    return counter_point(metrics.collect(hardware=False))


def collect_host_telemetry() -> dict[str, Any]:
    sample = metrics.collect(hardware=True)
    ram = sample["ram"]
    system = platform.system()
    return {
        **{key: sample[key] for key in FIELDS},
        **{key: sample.get(key) for key in metrics.NETWORK_FIELDS},
        "source": "live", "updates": sample.get("updates"), "disk": sample.get("disk"),
        "host": f"{'macOS' if system == 'Darwin' else system} · {platform.machine()}",
        "unified_mem_used_gb": round(ram["used"] / 2**30, 2) if ram else None,
        "unified_mem_total_gb": round(ram["total"] / 2**30, 2) if ram else None,
        "unified_mem_pct": round(100 * ram["used"] / ram["total"], 1) if ram else None,
        "cpu_load_pct": sample["cpu_pct"],
        "gpu_load_pct": sample["gpu_pct"],
        "gpu_status": "Measured" if sample["gpu_pct"] is not None else "Unavailable",
        "ane_status": "Unavailable",
        "metal_active": None,
    }


class HostReadings:
    """Single flight per dashboard. Fleet responses never wait for native counters."""

    MAX_AGE = 30

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._instance_id = secrets.token_hex(16)
        self._updated = float("-inf")
        self._wall_updated = float("-inf")
        self._generation = 0
        self._sample: dict[str, Any] = {}
        self._pending: threading.Event | None = None

    def _refresh(self, ready: threading.Event) -> None:
        # Charge collection time (including a suspended probe) to this sample.
        mono, wall = time.monotonic(), time.time()
        try:
            sample = collect_host_telemetry()
        except Exception:
            # A native adapter failure must not log host-specific diagnostics.
            sample = {**empty_health(), "source": "live", "unavailable": True}
        with self._lock:
            self._sample = sample
            self._updated, self._wall_updated = mono, wall
            # Generations are ordered only within this dashboard instance.
            self._generation += 1
            self._pending = None
            ready.set()

    def _age(self) -> float:
        return max(time.monotonic() - self._updated, time.time() - self._wall_updated)

    def _cached(self, age: float) -> dict[str, Any]:
        return {**self._sample, "instance_id": self._instance_id, "generation": self._generation,
                "observed_at": self._wall_updated, "fresh_ms": int((self.MAX_AGE - age) * 1000)}

    def snapshot(self, *, wait: bool = False) -> dict[str, Any]:
        with self._lock:
            age = self._age()
            if age < 2:
                return self._cached(age)
            if self._pending is None:
                self._pending = threading.Event()
                try:
                    threading.Thread(target=self._refresh, args=(self._pending,), daemon=True).start()
                except RuntimeError:
                    self._pending = None
                    return {**empty_health(), "source": "live", "instance_id": self._instance_id, "unavailable": True}
            ready = self._pending
        if wait:
            ready.wait(metrics.PROVIDER_TIMEOUT + 0.1)
        with self._lock:
            age = self._age()
            if age < self.MAX_AGE:
                return self._cached(age)
        return {**empty_health(), "source": "live", "instance_id": self._instance_id, "pending": True}


def demo_hardware(now: float | None = None) -> dict[str, Any]:
    """All demo projections use the same synthetic two-second sampling interval."""
    tick = 2 * math.floor((time.time() if now is None else now) / 2)
    wave = math.sin(tick / 7.0)
    cpu = round(34.0 + 6.0 * wave, 1)
    gpu = round(78.0 + 7.5 * wave, 1)
    used = round(16.0 + 1.1 * math.cos(tick / 11.0), 1)
    return {
        **empty_health(), "source": "demo", "updates": demo_updates("workstation", sampled_at=tick),
        "host": "Mac Studio · macOS",
        "chip": "Apple M2 Max", "gpu_memory_type": "unified",
        "unified_mem_used_gb": used, "unified_mem_total_gb": 32.0,
        "unified_mem_pct": round(100 * used / 32, 1),
        "memory_pressure_level": "normal", "memory_pressure_free_pct": round(100 - 100 * used / 32, 1),
        "swap_used_gb": 0.25, "swap_total_gb": 2.0, "swap_percent": 12.5,
        "thermal_state": "nominal", "cpu_temp_c": 52.5, "cpu_load_pct": cpu,
        "gpu_load_pct": gpu, "gpu_temp_c": 49, "gpu_status": "Demo (simulated)",
        "ane_status": "Demo (simulated)", "metal_active": None, "smart_status": "healthy",
    }
