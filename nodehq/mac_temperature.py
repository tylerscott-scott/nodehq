"""One-shot macOS temperature probe, isolated because IOKit symbols vary by OS.

Only match the vendor temperature usage. Emit one number, never service names.
The process exits immediately after sampling, releasing its Core Foundation objects.
"""

from __future__ import annotations

import ctypes as ct
import re


def cpu_sensor(label: str) -> bool:
    return bool(re.match(
        r"^(?:(?:PMU\s+)?tdie[0-9]+\b|[pe]ACC\s+MTR\s+Temp\s+Sensor[0-9]+\b"
        r"|[pe]acc.*die|cpu.*(?:core|die|temp)|soc.*die)", label.strip(), re.I,
    ))


def die_temperature() -> float | None:
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    io = ct.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    ptr = ct.c_void_p

    def bind(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.restype = result
        fn.argtypes = args
        return fn

    create_string = bind(cf, "CFStringCreateWithCString", ptr, ptr, ct.c_char_p, ct.c_uint32)
    create_number = bind(cf, "CFNumberCreate", ptr, ptr, ct.c_long, ptr)
    dictionary = bind(cf, "CFDictionaryCreate", ptr, ptr, ptr, ptr, ct.c_long, ptr, ptr)
    count = bind(cf, "CFArrayGetCount", ct.c_long, ptr)
    item = bind(cf, "CFArrayGetValueAtIndex", ptr, ptr, ct.c_long)
    type_id = bind(cf, "CFGetTypeID", ct.c_ulong, ptr)
    string_type = bind(cf, "CFStringGetTypeID", ct.c_ulong)
    copy_string = bind(cf, "CFStringGetCString", ct.c_bool, ptr, ptr, ct.c_long, ct.c_uint32)
    create = bind(io, "IOHIDEventSystemClientCreate", ptr, ptr)
    match = bind(io, "IOHIDEventSystemClientSetMatching", None, ptr, ptr)
    services = bind(io, "IOHIDEventSystemClientCopyServices", ptr, ptr)
    prop = bind(io, "IOHIDServiceClientCopyProperty", ptr, ptr, ptr)
    event = bind(io, "IOHIDServiceClientCopyEvent", ptr, ptr, ct.c_long, ptr, ct.c_uint32)
    read = bind(io, "IOHIDEventGetFloatValue", ct.c_double, ptr, ct.c_uint32)

    utf8 = 0x08000100
    client = create(None)
    product = create_string(None, b"Product", utf8)
    keys = (ptr * 2)(*(create_string(None, key, utf8) for key in (b"PrimaryUsagePage", b"PrimaryUsage")))
    values = (ptr * 2)(*(create_number(None, 3, ct.byref(ct.c_int32(n))) for n in (0xFF00, 5)))
    if not (client and product and all(keys) and all(values)):
        return None
    criteria = dictionary(None, keys, values, 2,
                          ct.byref(ct.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                          ct.byref(ct.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
    if not criteria:
        return None
    match(client, criteria)
    sensors = services(client)
    readings = []
    for index in range(min(count(sensors), 256) if sensors else 0):
        sensor = item(sensors, index)
        name = prop(sensor, product) if sensor else None
        buf = ct.create_string_buffer(128)
        if not name or type_id(name) != string_type() or not copy_string(name, buf, len(buf), utf8):
            continue
        if cpu_sensor(buf.value.decode("utf-8", "replace")):
            sample = event(sensor, 15, None, 0)  # kIOHIDEventTypeTemperature
            value = read(sample, 15 << 16) if sample else None
            if value is not None and 0 < value <= 150:
                readings.append(value)
    return max(readings, default=None)


if __name__ == "__main__":
    temperature = die_temperature()
    if temperature is not None:
        print(f"{temperature:.1f} C")
