"""Native GPU counters and optional read-only adapter diagnostics."""

from __future__ import annotations

import ctypes as ct
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from nodehq.hardware_commands import diagnostic
from nodehq.helper.readings import number


def _mac_gpu() -> float | None:
    # Some accelerators expose a percentage directly in the I/O Registry.
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    io = ct.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    ptr = ct.c_void_p
    io.IOServiceMatching.restype = ptr
    io.IOServiceGetMatchingService.argtypes = [ct.c_uint32, ptr]
    io.IOServiceGetMatchingService.restype = ct.c_uint32
    io.IORegistryEntryCreateCFProperty.argtypes = [ct.c_uint32, ptr, ptr, ct.c_uint32]
    io.IORegistryEntryCreateCFProperty.restype = ptr
    cf.CFStringCreateWithCString.restype = ptr
    cf.CFRelease.argtypes = [ptr]
    cf.CFGetTypeID.argtypes = [ptr]
    cf.CFDictionaryGetValue.argtypes = [ptr, ptr]
    cf.CFDictionaryGetValue.restype = ptr
    cf.CFNumberGetValue.argtypes = [ptr, ct.c_long, ptr]

    with ExitStack() as refs:
        def key(name: bytes) -> int:
            string = cf.CFStringCreateWithCString(None, name, 0x08000100)  # UTF-8
            if not string:
                raise OSError
            refs.callback(cf.CFRelease, string)
            return string

        service = io.IOServiceGetMatchingService(0, io.IOServiceMatching(b"IOAccelerator"))
        if not service:
            return None
        refs.callback(io.IOObjectRelease, service)
        stats = io.IORegistryEntryCreateCFProperty(service, key(b"PerformanceStatistics"), None, 0)
        if not stats:
            return None
        refs.callback(cf.CFRelease, stats)
        if cf.CFGetTypeID(stats) != cf.CFDictionaryGetTypeID():
            return None
        value = cf.CFDictionaryGetValue(stats, key(b"Device Utilization %"))
        number = ct.c_double()
        if value and cf.CFGetTypeID(value) == cf.CFNumberGetTypeID():
            if cf.CFNumberGetValue(value, 13, ct.byref(number)):  # kCFNumberDoubleType
                return number.value
    return None


def _windows_gpu() -> float | None:
    # PDH GPU Engine instances are per process. Sum each engine independently.
    class Value(ct.Structure):
        _fields_ = [("status", ct.c_uint32), ("percent", ct.c_double)]

    class Item(ct.Structure):
        _fields_ = [("name", ct.c_wchar_p), ("value", Value)]

    pdh = ct.WinDLL("pdh.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    query, counter = ct.c_void_p(), ct.c_void_p()
    if pdh.PdhOpenQueryW(None, 0, ct.byref(query)):
        return None
    try:
        path = r"\GPU Engine(*)\Utilization Percentage"
        if pdh.PdhAddEnglishCounterW(query, path, 0, ct.byref(counter)):
            return None
        if pdh.PdhCollectQueryData(query):
            return None
        time.sleep(0.2)
        if pdh.PdhCollectQueryData(query):
            return None
        size, count = ct.c_uint32(), ct.c_uint32()
        args = (counter, 0x200, ct.byref(size), ct.byref(count))  # PDH_FMT_DOUBLE
        pdh.PdhGetFormattedCounterArrayW(*args, None)
        if not 0 < size.value <= 8 * 1024 * 1024:
            return None
        buffer = ct.create_string_buffer(size.value)
        if pdh.PdhGetFormattedCounterArrayW(*args, buffer):
            return None
        engines: dict[str, float] = {}
        for item in (Item * count.value).from_buffer(buffer):
            engine = (item.name or "").partition("_luid_")[2]
            if engine and item.value.status in (0, 1) and 0 <= item.value.percent <= 100:
                engines[engine] = engines.get(engine, 0.0) + item.value.percent
        return round(max(engines.values()), 1) if engines else None
    finally:
        pdh.PdhCloseQuery(query)


def gpu_percent() -> float | None:
    if sys.platform == "darwin":
        return _mac_gpu()
    if sys.platform == "win32":
        return _windows_gpu()
    if sys.platform.startswith("linux"):
        for path in sorted(Path("/sys/class/drm").glob("card[0-9]*/device/gpu_busy_percent")):
            try:
                percent = int(path.read_text(encoding="ascii"))
                if 0 <= percent <= 100:
                    return percent
            except (OSError, ValueError):
                continue
    return None


def _adapter(load: object, used: object, total: object, temp: object) -> dict[str, Any]:
    used_mb, total_mb = number(used, 2**22), number(total, 2**22)
    if not total_mb or (used_mb is not None and used_mb > total_mb):
        used_mb = total_mb = None
    return {"gpu_pct": number(load), "gpu_temp_c": number(temp, 150),
            "vram_used_mb": used_mb, "vram_total_mb": total_mb,
            "gpu_memory_type": "dedicated" if total_mb else None}


def _prefer_utilization(adapters: Iterable[dict[str, Any]]) -> dict[str, Any]:
    # Never combine measurements from adapters we cannot positively match.
    partial = {}
    for data in adapters:
        if data["gpu_pct"] is not None:
            return data
        if not partial and any(value is not None for value in data.values()):
            partial = data
    return partial


def parse_nvidia_smi(text: str) -> dict[str, Any]:
    rows = (row.split(",") for row in text.splitlines())
    return _prefer_utilization(_adapter(*fields) for fields in rows if len(fields) == 4)


def _counter(path: Path, divisor: int = 1) -> float | None:
    try:
        return int(path.read_text(encoding="ascii")) / divisor
    except (OSError, ValueError, OverflowError):
        return None


def _drm_adapters() -> Iterator[dict[str, Any]]:
    for device in sorted(Path("/sys/class/drm").glob("card[0-9]*/device")):
        if not device.parent.name[4:].isdigit():
            continue
        temp = next(iter(sorted(device.glob("hwmon/hwmon*/temp1_input"))), None)
        yield _adapter(_counter(device / "gpu_busy_percent"),
                       _counter(device / "mem_info_vram_used", 2**20),
                       _counter(device / "mem_info_vram_total", 2**20),
                       _counter(temp, 1000) if temp else None)


def gpu_details() -> dict[str, Any]:
    if sys.platform == "darwin":
        return {"gpu_pct": number(_mac_gpu())}
    if sys.platform != "win32" and not sys.platform.startswith("linux"):
        return {}
    nvidia = parse_nvidia_smi(diagnostic("nvidia", timeout=0.35))
    if nvidia.get("gpu_pct") is not None:
        return nvidia
    if sys.platform == "win32":
        # PDH reports the busiest engine, possibly on a different adapter.
        try:
            load = number(_windows_gpu())
        except (OSError, AttributeError):
            load = None
        return nvidia if load is None and nvidia else {"gpu_pct": load}
    drm = _prefer_utilization(_drm_adapters())
    return nvidia if drm.get("gpu_pct") is None and nvidia else drm
