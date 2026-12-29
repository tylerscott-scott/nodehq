"""Best-effort, read-only GPU counters. No external commands or driver tools."""

from __future__ import annotations

import ctypes as ct
import sys
import time
from contextlib import ExitStack
from pathlib import Path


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
