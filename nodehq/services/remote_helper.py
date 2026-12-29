"""Server-only pairings and last-good readings for the Live device cards."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from nodehq.devices import local_devices
from nodehq.helper import address, allowed, valid_token
from nodehq.helper.metrics import valid_value

MAX_BYTES = 4096
MAX_AGE = 30
TIMEOUT = 1.5
METRICS = ("cpu_pct", "ram", "gpu_pct", "disk")


@dataclass(frozen=True)
class Pair:
    url: str
    token: str = field(repr=False)


def pairing(config: Any) -> Pair | None:
    if not isinstance(config, dict) or not valid_token(config.get("token")):
        return None
    raw = config.get("url")
    if not isinstance(raw, str) or not raw.isascii() or any(c.isspace() for c in raw):
        return None
    try:
        url = urlsplit(raw)
        ip = address(url.hostname or "")
        if (not allowed(ip) or url.scheme != "http" or url.username is not None
                or url.path not in ("", "/", "/metrics") or url.query or url.fragment
                or url.port == 0):
            return None
        # Only pass a newly constructed numeric URL to the transport.
        host = f"[{ip}]" if ip.version == 6 else str(ip)
        return Pair(f"http://{host}:{url.port or 80}/metrics", config["token"])
    except ValueError:
        return None


def validate(data: Any) -> dict[str, Any]:
    if (not isinstance(data, dict) or data.keys() != {"version", "timestamp", "reasons", *METRICS}
            or type(data["version"]) is not int or data["version"] != 1
            or type(data["timestamp"]) not in (int, float)
            or not 0 < data["timestamp"] < 2**53):
        raise ValueError
    missing = {key: "unavailable" for key in METRICS if data[key] is None}
    if data["reasons"] != missing:
        raise ValueError
    if any(not valid_value(key, data[key]) for key in METRICS if key not in missing):
        raise ValueError
    return {key: data[key] for key in (*METRICS, "timestamp")}


async def read_snapshot(transport: httpx.AsyncHTTPTransport, pair: Pair) -> dict[str, Any]:
    # A single raw request: no redirect handling, proxy environment, cookies or
    # client-level logging of remote status text. Bound the entire exchange.
    request = httpx.Request("GET", pair.url, headers={
        "Authorization": f"Bearer {pair.token}", "Accept-Encoding": "identity",
    })
    async with asyncio.timeout(TIMEOUT):
        response = await transport.handle_async_request(request)
        try:
            media = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if (response.status_code != 200 or media != "application/json"
                    or response.headers.get("content-encoding", "identity") != "identity"
                    or int(response.headers.get("content-length", "0")) > MAX_BYTES):
                raise ValueError
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_BYTES:
                    raise ValueError
                body.extend(chunk)
            return validate(json.loads(body.decode("utf-8")))
        finally:
            await response.aclose()


class HelperStats:
    """One cache per app. Fleet requests only look up state, never wait for I/O to a peer."""

    def __init__(self) -> None:
        self.names: dict[str, tuple[str, ...]] = {}
        self.targets: dict[str, Pair | None] = {}
        self.samples: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()
        self.next_poll = 0.0

    def attach(self, devices: list[dict[str, Any]]) -> None:
        self.names = {}
        for device in devices:
            host = device["hostname"]
            keys = (device["id"], device.get("lan_id"), host, host.split(".")[0])
            self.names[device["id"]] = tuple(key.lower() for key in keys if key)
        self._refresh()
        for device in devices:
            if device["id"] in self.targets:
                device["helper"] = self.snapshot(device["id"])

    def _refresh(self) -> None:
        config = local_devices().get("helpers")
        entries = {k.lower(): v for k, v in config.items()} if isinstance(config, dict) else {}
        targets = {}
        for device_id, keys in self.names.items():
            for key in keys:
                if key in entries:
                    targets[device_id] = pairing(entries[key])
                    break
        if targets != self.targets:
            self.samples = {key: value for key, value in self.samples.items()
                            if key in targets and targets[key] == self.targets.get(key)}
            self.targets = targets
            self.next_poll = 0

    def snapshot(self, key: str) -> dict[str, Any]:
        sample = self.samples.get(key, {"state": "pending"})
        if sample["state"] == "live" and abs(time.time() - sample["timestamp"]) > MAX_AGE:
            return {**sample, "state": "stale"}
        return sample

    async def _update(self, transport: httpx.AsyncHTTPTransport, key: str, pair: Pair | None) -> None:
        previous = self.samples.get(key, {})
        try:
            if pair is None:
                raise ValueError
            sample = await read_snapshot(transport, pair)
            if abs(time.time() - sample["timestamp"]) > MAX_AGE:
                sample = {**previous, "state": "stale"}
            else:
                sample["state"] = "live"
        except (httpx.HTTPError, OSError, TimeoutError, ValueError, RecursionError):
            sample = {**previous, "state": "offline"}
        # A config change while this request was in flight invalidates its result.
        if key in self.targets and self.targets[key] == pair:
            self.samples[key] = sample

    async def poll(self) -> dict[str, dict[str, Any]]:
        async with self.lock:
            # A Live view can stay open indefinitely without another fleet request.
            self._refresh()
            if self.targets and time.monotonic() >= self.next_poll:
                limits = httpx.Limits(max_connections=16)
                async with httpx.AsyncHTTPTransport(trust_env=False, limits=limits) as transport:
                    await asyncio.gather(*(self._update(transport, key, pair)
                                           for key, pair in self.targets.items()))
                self.next_poll = time.monotonic() + 2
                self._refresh()
            return {key: self.snapshot(key) for key in self.targets}
