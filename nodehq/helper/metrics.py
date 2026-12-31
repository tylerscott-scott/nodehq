"""Local OS counters only. A missing counter never invalidates the other readings."""

from __future__ import annotations

import ctypes as ct
import math
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from queue import Queue
from typing import Any

from nodehq.helper.updates import collect_updates
from nodehq.helper import gpu, sensors, smart
from nodehq.helper.readings import empty_health, validate_health

NETWORK_FIELDS = ("net_rx_bps", "net_tx_bps")


def rate(value: Any) -> float | None:
    if type(value) in (int, float) and 0 <= value <= sys.float_info.max:
        return float(value)
    return None


class NetworkRates:
    """One process-local baseline, accessed serially by the network worker."""

    def __init__(self) -> None:
        self.previous: tuple[float, int, int] | None = None

    def __call__(self) -> tuple[float | None, float | None]:
        previous, self.previous = self.previous, None
        try:
            import psutil  # Optional, including on standalone helpers.

            counters = psutil.net_io_counters(nowrap=False)
            rx, tx = counters.bytes_recv, counters.bytes_sent
            now = time.monotonic()
        except (ImportError, OSError, AttributeError, NotImplementedError):
            return None, None
        if (not math.isfinite(now) or type(rx) is not int or type(tx) is not int
                or not 0 <= rx < 2**64 or not 0 <= tx < 2**64):
            return None, None
        self.previous = now, rx, tx
        if previous is None:
            return None, None
        elapsed = now - previous[0]
        if elapsed <= 0 or not math.isfinite(elapsed):
            return None, None
        # A reset invalidates just that direction for one interval.
        return rate((rx - previous[1]) / elapsed), rate((tx - previous[2]) / elapsed)


def _mach_stats(flavor: int) -> list[int]:
    # host_info.h: HOST_CPU_LOAD_INFO (3), HOST_VM_INFO64 (4).
    lib = ct.CDLL(None)
    host = lib.mach_host_self()
    words = (ct.c_uint32 * 64)()
    length = ct.c_uint32(len(words))
    read = lib.host_statistics if flavor == 3 else lib.host_statistics64
    try:
        if read(host, flavor, words, ct.byref(length)):
            raise OSError
        return words[:length.value]
    finally:
        task = ct.c_uint32.in_dll(lib, "mach_task_self_")
        lib.mach_port_deallocate(task, host)


def _cpu_ticks() -> tuple[int, int]:
    """Return elapsed and idle ticks. Windows kernel time already includes idle."""
    if sys.platform == "darwin":
        user, system, idle, nice = _mach_stats(3)
        return user + system + idle + nice, idle
    if sys.platform == "win32":
        # GetSystemTimes only covers the calling thread's primary group.
        groups = ct.windll.kernel32.GetActiveProcessorGroupCount
        groups.restype = ct.c_ushort
        if groups() != 1:
            raise OSError
        idle, kernel, user = ct.c_uint64(), ct.c_uint64(), ct.c_uint64()
        if not ct.windll.kernel32.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user)):
            raise OSError
        return kernel.value + user.value, idle.value
    with Path("/proc/stat").open(encoding="ascii") as source:
        fields = source.readline().split()
    # Guest time is included in user/nice. Treat I/O wait as idle.
    if fields[0] != "cpu":
        raise ValueError
    ticks = list(map(int, fields[1:9]))
    return sum(ticks), ticks[3] + ticks[4]


def _cpu() -> float:
    total, idle = _cpu_ticks()
    time.sleep(0.15)
    end, end_idle = _cpu_ticks()
    if end <= total or end_idle < idle:
        raise ValueError
    return round(100 * (1 - (end_idle - idle) / (end - total)), 1)


def _memory() -> tuple[int, int]:
    if sys.platform == "darwin":
        total = ct.c_uint64()
        size = ct.c_size_t(ct.sizeof(total))
        if ct.CDLL(None).sysctlbyname(b"hw.memsize", ct.byref(total), ct.byref(size), None, 0):
            raise OSError
        vm = _mach_stats(4)
        # vm_statistics64 in 32-bit words: active, wired and compressor pages.
        used = (vm[1] + vm[3] + vm[32]) * os.sysconf("SC_PAGE_SIZE")
        return used, total.value
    if sys.platform == "win32":
        class MemoryStatus(ct.Structure):
            _fields_ = [("length", ct.c_uint32), ("load", ct.c_uint32),
                        ("total", ct.c_uint64), ("available", ct.c_uint64),
                        ("remaining", ct.c_uint64 * 5)]

        status = MemoryStatus()
        status.length = ct.sizeof(status)
        if not ct.windll.kernel32.GlobalMemoryStatusEx(ct.byref(status)):
            raise OSError
        return status.total - status.available, status.total
    with Path("/proc/meminfo").open(encoding="ascii") as source:
        kb = {line.split(":")[0]: int(line.split()[1]) for line in source
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    return (kb["MemTotal"] - kb["MemAvailable"]) * 1024, kb["MemTotal"] * 1024


def _disk() -> tuple[int, int]:
    root = os.environ.get("SystemDrive", "C:") + "\\" if sys.platform == "win32" else "/"
    usage = shutil.disk_usage(root)
    return usage.used, usage.total


@dataclass(frozen=True)
class Providers:
    cpu_pct: Callable[[], float] = _cpu
    ram: Callable[[], tuple[int, int]] = _memory
    gpu_pct: Callable[[], float | None] = gpu.gpu_percent
    disk: Callable[[], tuple[int, int]] = _disk


def valid_value(key: str, value: Any) -> bool:
    if key in ("cpu_pct", "gpu_pct"):
        return type(value) in (int, float) and 0 <= value <= 100
    return (isinstance(value, dict) and value.keys() == {"used", "total"}
            and type(value["used"]) is int and type(value["total"]) is int
            and 0 <= value["used"] <= value["total"] < 2**63 and value["total"] > 0)


PROVIDER_TIMEOUT = 0.65


class _Worker:
    """One reusable daemon per counter. A stuck native call cannot be cancelled."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: Queue[tuple[Callable[[], Any], Future[Any]]] = Queue(maxsize=1)
        self.pending: Future[Any] | None = None
        self.expires = 0.0

    def submit(self, read: Callable[[], Any]) -> tuple[Future[Any], float]:
        with self.lock:
            if self.pending is None:
                threading.Thread(target=self._run, daemon=True).start()
            if self.pending is None or self.pending.done():
                self.expires = time.monotonic() + PROVIDER_TIMEOUT
                self.pending = Future()
                self.jobs.put_nowait((read, self.pending))
            return self.pending, self.expires

    def _run(self) -> None:
        while True:
            read, job = self.jobs.get()
            try:
                value = read()
            except Exception:
                value = None
            job.set_result(value if time.monotonic() <= self.expires else None)
            self.jobs.task_done()


_workers = {name: _Worker() for name in vars(Providers())}
_network_worker = _Worker()
_network = NetworkRates()


def collect_network(*, deadline: float = float("inf")) -> dict[str, float | None]:
    job, expires = _network_worker.submit(_network)
    try:
        values = job.result(timeout=max(0, min(deadline, expires) - time.monotonic()))
    except TimeoutError:
        values = None
    return dict(zip(NETWORK_FIELDS, values or (None, None)))


_health_workers = {name: _Worker() for name in (
    "cpu_pct", "ram", "disk", "gpu", "temps", "swap", "smart", "chip", "thermal", "pressure",
)}


def _details() -> dict[str, Callable[[], dict[str, Any]]]:
    reads = {"gpu": gpu.gpu_details, "temps": sensors.temperatures,
             "swap": sensors.swap, "smart": smart.collect_smart}
    if sys.platform == "darwin":
        reads.update(chip=sensors.mac_chip, thermal=sensors.mac_thermal, pressure=sensors.mac_memory)
    return reads


def collect(providers: Providers | None = None, *, deadline: float = float("inf"),
            hardware: bool | None = None, network: bool = True, updates: bool = True) -> dict[str, Any]:
    # A caller supplying the four original providers never triggers additional
    # host reads by default. The HTTP handler explicitly negotiates details.
    if hardware is None:
        hardware = providers is None
    # Launch together. Concurrent requests share only the in-flight call and
    # its original deadline, never a backlog of stale work or replacement threads.
    deadline = min(deadline, time.monotonic() + PROVIDER_TIMEOUT)
    workers = _health_workers if hardware else _workers
    jobs = {key: workers[key].submit(read) for key, read in vars(providers or Providers()).items()
            if key != "gpu_pct" or not hardware}
    reasons: dict[str, str] = {}
    result: dict[str, Any] = {"version": 1, "reasons": reasons}
    if hardware:
        details = {key: _health_workers[key].submit(read) for key, read in _details().items()}
    if providers is None and updates:
        result["updates"] = collect_updates(max(0, min(0.1, deadline - time.monotonic())))
    if network:
        result.update(collect_network(deadline=deadline))
    if hardware:
        result.update(empty_health())
        result["gpu_pct"] = None
        for job, expires in details.values():
            try:
                fields = job.result(timeout=max(0, min(deadline, expires) - time.monotonic()))
                if fields:
                    result.update(validate_health(result | fields))
                    if valid_value("gpu_pct", fields.get("gpu_pct")):
                        result["gpu_pct"] = fields["gpu_pct"]
            except (TimeoutError, ValueError, TypeError):
                continue
        if result["gpu_pct"] is None:
            reasons["gpu_pct"] = "unavailable"
    for key, (job, expires) in jobs.items():
        try:
            value = job.result(timeout=max(0, min(deadline, expires) - time.monotonic()))
            if key in ("ram", "disk"):
                used, total = value
                value = {"used": used, "total": total}
            if not valid_value(key, value):
                raise ValueError
            result[key] = value
        except Exception:
            # Never forward native errors or host identifiers.
            result[key] = None
            reasons[key] = "unavailable"
    result["timestamp"] = time.time()
    return result
