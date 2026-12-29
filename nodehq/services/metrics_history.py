"""Process-local history of percentage readings. No credentials or raw snapshots."""

from __future__ import annotations

from collections import OrderedDict, deque
from math import fsum, sin
import re
from threading import Lock
import time
from typing import Any, NamedTuple

from nodehq.helper.metrics import valid_value

WINDOWS = {"15m": 900, "1h": 3600, "6h": 21600}
MAX_POINTS = 4320  # Six hours at the Live view's five-second polling interval.
MAX_DEVICES = 128
DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def valid_id(value: str) -> bool:
    return bool(DEVICE_ID.fullmatch(value)) and ".." not in value


class Point(NamedTuple):
    ts: float
    cpu_percent: float | None
    memory_percent: float | None
    disk_percent: float | None
    gpu_percent: float | None


def _percent(value: Any) -> float | None:
    return float(value) if valid_value("cpu_pct", value) else None


def _capacity(value: Any) -> float | None:
    if valid_value("ram", value):
        return round(100 * value["used"] / value["total"], 2)
    return None


def counter_point(sample: dict[str, Any]) -> Point:
    """Map the shared native counter format used by the host and paired helpers."""
    return Point(min(time.time(), sample["timestamp"]), _percent(sample.get("cpu_pct")),
                 _capacity(sample.get("ram")), _capacity(sample.get("disk")),
                 _percent(sample.get("gpu_pct")))


def _demo(device_id: str, seconds: int, end: int) -> list[Point]:
    # Fixed phase and one-minute spacing keep overlapping windows identical.
    if device_id not in {"workstation", "windows-pc"}:
        return []
    peer = device_id == "windows-pc"
    points = []
    for minute in range(-seconds // 60, 1):
        t = minute + (17 if peer else 0)
        load = sin(t / 7) + 0.45 * sin(t / 2.3) + 0.25 * sin(t / 1.4)
        points.append(Point(
            end + minute * 60,
            round((22 if peer else 34) + 10 * load, 1),
            round((40 if peer else 50) + 4 * sin(t / 18) + load, 1),
            round((58.2 if peer else 63.4) + minute / 300 + 0.15 * sin(t / 13), 2),
            round((34 if peer else 76) + 9 * load + 3 * sin(t / 4), 1),
        ))
    return points


def _summary(points: list[Point]) -> dict[str, Any]:
    summary = {}
    for index, metric in enumerate(("cpu", "memory", "disk", "gpu"), start=1):
        values = [p[index] for p in points if p[index] is not None]
        if values:
            summary[metric] = {"min": min(values), "max": max(values),
                               "avg": round(fsum(values) / len(values), 2)}
        elif metric != "gpu":
            summary[metric] = {"min": None, "max": None, "avg": None}
    return summary


class MetricsHistory:
    def __init__(self, max_points: int = MAX_POINTS, max_devices: int = MAX_DEVICES) -> None:
        if not 1 <= max_points <= MAX_POINTS or not 1 <= max_devices <= MAX_DEVICES:
            raise ValueError("Invalid history limits")
        self._max_points = max_points
        self._max_devices = max_devices
        self._lock = Lock()
        # Hold early local readings under None until the fleet identifies this host.
        self._rings: OrderedDict[str | None, deque[Point]] = OrderedDict()
        self._host_id: str | None = None
        self.demo_end = int(time.time() // 60) * 60

    def set_host_id(self, device_id: str) -> None:
        if not valid_id(device_id):
            return
        with self._lock:
            if device_id == self._host_id:
                return
            previous = self._rings.pop(self._host_id, None)
            self._rings.pop(device_id, None)
            if self._host_id is None and previous:
                self._rings[device_id] = previous
            self._host_id = device_id

    def forget(self, device_id: str) -> None:
        with self._lock:
            self._rings.pop(device_id, None)

    def record(self, device_id: str | None, point: Point) -> None:
        if device_id is not None and not valid_id(device_id):
            return
        if not 0 < point.ts < 2**53 or all(value is None for value in point[1:]):
            return
        with self._lock:
            key = self._host_id if device_id is None else device_id
            if key not in self._rings:
                if len(self._rings) >= self._max_devices:
                    self._rings.popitem(last=False)
                self._rings[key] = deque(maxlen=self._max_points)
            self._rings[key].append(point)
            self._rings.move_to_end(key)

    def record_host(self, hardware: dict[str, Any]) -> None:
        """Accept both Local AI hardware and the Windows host telemetry schema."""
        self.record(None, Point(
            time.time(),
            _percent(hardware.get("cpu_load_pct", hardware.get("cpu_percent"))),
            _percent(hardware.get("unified_mem_pct", hardware.get("memory_percent"))),
            _percent(hardware.get("disk_percent")),
            _percent(hardware.get("gpu_load_pct", hardware.get("gpu_percent"))),
        ))

    def read(self, device_id: str, window: str = "1h", *, demo: bool = False,
             now: float | None = None) -> dict[str, Any]:
        if not valid_id(device_id) or window not in WINDOWS:
            raise ValueError("Invalid history request")
        seconds = WINDOWS[window]
        if demo:
            points = _demo(device_id, seconds, self.demo_end)
        else:
            end = time.time() if now is None else now
            with self._lock:
                key = None if self._host_id is None and device_id == "host" and None in self._rings else device_id
                snapshot = list(self._rings.get(key, ()))
            # Concurrent polls and independent device clocks can finish out of order.
            points = sorted((p for p in snapshot if end - seconds <= p.ts <= end),
                            key=lambda p: p.ts)
        return {"device_id": device_id, "window": window,
                "points": [p._asdict() for p in points], "summary": _summary(points)}
