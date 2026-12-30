"""Process-local history of percentages and byte rates. No credentials or raw snapshots."""

from __future__ import annotations

from bisect import bisect_left
from collections import OrderedDict
from math import fsum, sin
from operator import attrgetter
import re
from threading import Lock
import time
from typing import Any, NamedTuple

from nodehq.helper.metrics import rate, valid_value

WINDOWS = {"15m": 900, "1h": 3600, "6h": 21600}
HOST_INTERVAL = 5
MAX_POINTS = WINDOWS["6h"] // HOST_INTERVAL
MAX_DEVICES = 128
MAX_SPARK_POINTS = 60
SPARK_MAX_AGE = 30
SPARK_FIELDS = ("cpu_percent", "memory_percent", "net_rx_bps", "net_tx_bps")
DEMO_PROFILES = {"workstation": (0, 34, 50), "windows-pc": (17, 22, 40),
                 "mini-pc": (34, 15, 26), "iphone": (51, 18, 46), "ipad": (68, 13, 38)}
DEVICE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(DEVICE_ID.fullmatch(value)) and ".." not in value


class Point(NamedTuple):
    ts: float
    cpu_percent: float | None
    memory_percent: float | None
    disk_percent: float | None
    gpu_percent: float | None
    net_rx_bps: float | None = None
    net_tx_bps: float | None = None


def _percent(value: Any) -> float | None:
    return float(value) if valid_value("cpu_pct", value) else None


def _capacity(value: Any) -> float | None:
    if valid_value("ram", value):
        return round(100 * value["used"] / value["total"], 2)
    return None


def counter_point(sample: dict[str, Any], *, now: float | None = None) -> Point:
    """Map the shared native counter format used by the host and paired helpers."""
    limit = time.time() if now is None else now
    return Point(min(limit, sample["timestamp"]), _percent(sample.get("cpu_pct")),
                 _capacity(sample.get("ram")), _capacity(sample.get("disk")),
                 _percent(sample.get("gpu_pct")), rate(sample.get("net_rx_bps")),
                 rate(sample.get("net_tx_bps")))


def demo_usage(device_id: str, minute: int = 0) -> tuple[float, float]:
    phase, cpu, memory = DEMO_PROFILES[device_id]
    t = minute + phase
    load = _load(t)
    return round(cpu + min(10, cpu / 2) * load, 1), round(memory + 4 * sin(t / 18) + load, 1)


def _load(t: int) -> float:
    return sin(t / 7) + 0.45 * sin(t / 2.3) + 0.25 * sin(t / 1.4)


def _demo(device_id: str, seconds: int, end: int) -> list[Point]:
    # Fixed phase and one-minute spacing keep overlapping windows identical.
    if device_id not in DEMO_PROFILES:
        return []
    phase = DEMO_PROFILES[device_id][0]
    peer = device_id == "windows-pc"
    points = []
    for minute in range(-seconds // 60, 1):
        t = minute + phase
        load = _load(t)
        points.append(Point(
            end + minute * 60,
            *demo_usage(device_id, minute),
            round((58.2 if peer else 63.4) + minute / 300 + 0.15 * sin(t / 13), 2),
            round((34 if peer else 76) + 9 * load + 3 * sin(t / 4), 1),
            round(1_200_000 + 540_000 * sin(t / 4) + 240_000 * load, 1),
            round(340_000 + 160_000 * sin(t / 3) + 70_000 * sin(t / 1.7), 1),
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


def _bucket(ts: float) -> int:
    return int(ts) // HOST_INTERVAL * HOST_INTERVAL


class _Series:
    """Keep timestamps sorted, even when concurrent requests finish out of order."""

    def __init__(self, host: bool) -> None:
        self.points: list[Point] = []
        # Track the newest entirely unavailable measurement so sparklines do
        # not present an older reading as current after counters fail.
        self.latest_unavailable: float = 0.0
        # Only host buckets combine sources. Track each metric independently
        # so a late partial result cannot overwrite a newer value.
        self._times: dict[float, list[float]] | None = {} if host else None

    def add(self, point: Point, limit: int) -> None:
        times = self._times
        start = _bucket(point.ts) if times is not None else point.ts
        index = bisect_left(self.points, start, key=attrgetter("ts"))
        if times is not None:
            if start in times:
                previous = self.points[index]
                values = list(previous[1:])
                for i, value in enumerate(point[1:]):
                    if value is not None and point.ts >= times[start][i]:
                        values[i] = value
                        times[start][i] = point.ts
                self.points[index] = Point(max(previous.ts, point.ts), *values)
                return
            times[start] = [point.ts if v is not None else 0 for v in point[1:]]
        self.points.insert(index, point)
        if len(self.points) > limit:
            oldest = self.points.pop(0)
            if times is not None:
                del times[_bucket(oldest.ts)]


class MetricsHistory:
    def __init__(self, max_points: int = MAX_POINTS, max_devices: int = MAX_DEVICES) -> None:
        if not 1 <= max_points <= MAX_POINTS or not 1 <= max_devices <= MAX_DEVICES:
            raise ValueError("Invalid history limits")
        self._max_points = max_points
        self._max_devices = max_devices
        self._lock = Lock()
        # Hold early local readings under None until the fleet identifies this host.
        self._rings: OrderedDict[str | None, _Series] = OrderedDict()
        self._host_id: str | None = None
        self._awaiting_fleet = True
        self._suspended = False
        self.demo_end = int(time.time() // 60) * 60

    def suspend(self) -> None:
        """Retain the last confirmed rings privately until fleet reconciliation."""
        with self._lock:
            self._suspended = True

    def set_host_id(self, device_id: str | None, *, resume: bool = True) -> None:
        if not valid_id(device_id):
            device_id = None
        with self._lock:
            if resume:
                self._suspended = False
            if not self._awaiting_fleet and device_id == self._host_id:
                return
            previous = self._rings.pop(self._host_id, None)
            self._rings.pop(device_id, None)
            if self._awaiting_fleet and device_id is not None and previous:
                self._rings[device_id] = previous
            self._awaiting_fleet = False
            self._host_id = device_id

    def forget(self, device_id: str) -> None:
        with self._lock:
            self._rings.pop(device_id, None)

    def record(self, device_id: str | None, point: Point) -> None:
        if device_id is not None and not valid_id(device_id):
            return
        if not 0 < point.ts < 2**53:
            return
        unavailable = all(value is None for value in point[1:])
        with self._lock:
            if self._suspended:
                return
            key = self._host_id if device_id is None else device_id
            if key is None and not self._awaiting_fleet:
                # Never transfer readings from an unidentified host to a later fleet.
                return
            if key not in self._rings:
                if len(self._rings) >= self._max_devices:
                    self._rings.popitem(last=False)
                self._rings[key] = _Series(host=key == self._host_id)
            series = self._rings[key]
            self._rings.move_to_end(key)
            if unavailable:
                series.latest_unavailable = max(series.latest_unavailable, point.ts)
                return
            series.add(point, self._max_points)

    def record_host(self, hardware: dict[str, Any]) -> None:
        """Accept both Local AI hardware and the Windows host telemetry schema."""
        if hardware.get("pending"):
            return  # The reader is still working. There is no new observation yet.
        self.record(None, Point(
            hardware.get("observed_at", time.time()),
            _percent(hardware.get("cpu_load_pct", hardware.get("cpu_percent"))),
            _percent(hardware.get("unified_mem_pct", hardware.get("memory_percent"))),
            _percent(hardware.get("disk_percent")),
            _percent(hardware.get("gpu_load_pct", hardware.get("gpu_percent"))),
            rate(hardware.get("net_rx_bps")),
            rate(hardware.get("net_tx_bps")),
        ))

    def attach_sparklines(self, devices: list[dict[str, Any]], points: int, *, demo: bool) -> None:
        """Project only the current fleet's short tails, without polling or scanning full rings."""
        if not 1 <= points <= MAX_SPARK_POINTS:
            raise ValueError("Invalid sparkline length")
        end = self.demo_end if demo else time.time()
        for device in devices:
            device.pop("sparklines", None)
            device.pop("sparklines_fresh_ms", None)
            device_id = device["id"]
            if device.get("status") in ("offline", "not_joined") or not valid_id(device_id):
                continue
            if demo:
                tail = _demo(device_id, (points - 1) * 60, self.demo_end)
                failed_at = 0.0
            else:
                helper = device.get("helper")
                available = device.get("history_available", True) and (
                    helper.get("state") == "live" if helper else device.get("is_self")
                )
                if not available:
                    continue
                with self._lock:
                    series_obj = None if self._suspended else self._rings.get(device_id)
                    tail = list(series_obj.points[-points:]) if series_obj else []
                    failed_at = series_obj.latest_unavailable if series_obj else 0.0
                tail = [p for p in tail if end - WINDOWS["15m"] <= p.ts <= end]
            if not tail or end - tail[-1].ts >= SPARK_MAX_AGE or failed_at > tail[-1].ts:
                continue
            series: dict[str, list[float | None]] = {"ts": [p.ts for p in tail]}
            for key in SPARK_FIELDS:
                values = [getattr(p, key) for p in tail]
                if any(value is not None for value in values):
                    series[key] = values
            if len(series) > 1:
                device["sparklines"] = series
                if not demo:
                    device["sparklines_fresh_ms"] = int((SPARK_MAX_AGE - max(0.0, end - tail[-1].ts)) * 1000)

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
                series = None if self._suspended else self._rings.get(device_id)
                snapshot = series.points.copy() if series else []
            points = [p for p in snapshot if end - seconds <= p.ts <= end]
        return {"device_id": device_id, "window": window,
                "points": [p._asdict() for p in points], "summary": _summary(points)}
