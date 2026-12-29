"""Server-only pairings and last-good readings for the Live device cards."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from nodehq.devices import devices_path, local_devices
from nodehq.helper import address, allowed, listed_ips, valid_token
from nodehq.helper.metrics import valid_value
from nodehq.services import tailscale

MAX_BYTES = 4096
MAX_AGE = 30
TIMEOUT = 1.5
CONCURRENCY = 16
METRICS = ("cpu_pct", "ram", "gpu_pct", "disk")
DeviceAddresses = dict[str, set[IPv4Address | IPv6Address]]


# httpcore traces can include a peer's entire response header block, including
# echoed credentials. Filter at the emitting logger, before handlers receive a
# record, and only in the task performing a private request.
_private_request = ContextVar("private_helper_request", default=False)


def _public_log(record: logging.LogRecord) -> bool:
    return not _private_request.get()


for _name in ("httpx", "httpcore", "httpcore.http11", "httpcore.connection", "httpcore.connection_pool"):
    logging.getLogger(_name).addFilter(_public_log)


@dataclass(frozen=True)
class Pair:
    url: str
    ip: IPv4Address | IPv6Address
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
        return Pair(f"http://{host}:{url.port or 80}/metrics", ip, config["token"])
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


def _current_addresses() -> DeviceAddresses:
    """Match the same stable IDs as fleet parsing, never LAN placeholder IPs."""
    try:
        status = tailscale.read_status()
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(status, dict) or status.get("BackendState") != "Running":
        return {}
    local, peers = status.get("Self"), status.get("Peer") or {}
    if not isinstance(local, dict) or not isinstance(peers, dict):
        return {}
    result: DeviceAddresses = {}
    for node in (local, *peers.values()):
        if not isinstance(node, dict):
            continue
        key = node.get("ID") or node.get("HostName") or str(node.get("DNSName") or "").split(".")[0]
        if key:
            device_id = str(key).lower()
            result[device_id] = listed_ips(node) if device_id not in result else set()
    return result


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

    def __init__(self, shared_root: Path | None = None) -> None:
        self.shared_root = shared_root
        self.names: dict[str, tuple[str, ...]] = {}
        self.targets: dict[str, Pair | None] = {}
        self.samples: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()
        self.next_poll = 0.0

    def attach(self, devices: list[dict[str, Any]]) -> None:
        ids: dict[str, list[str]] = defaultdict(list)
        lan_ids: dict[str, list[str]] = defaultdict(list)
        hosts: dict[str, list[str]] = defaultdict(list)
        names = {}
        for device in devices:
            device_id = device["id"]
            key = device_id.lower()
            lan = (device.get("lan_id") or "").lower()
            host = device["hostname"].lower().rstrip(".")
            short = host.split(".")[0]
            ids[key].append(device_id)
            if lan:
                lan_ids[lan].append(device_id)
            for name in {host, short}:
                hosts[name].append(device_id)
            names[device_id] = (key, lan, host, short)

        # A device ID reserves its key even if another device uses it as a
        # hostname. Never choose between two cards at the same priority.
        owners = hosts | lan_ids | ids
        self.names = {
            device_id: tuple(k for k in keys if k and owners[k] == [device_id])
            for device_id, keys in names.items() if len(ids[device_id.lower()]) == 1
        }
        self._refresh()
        for device in devices:
            if device["id"] in self.targets:
                device["helper"] = self.snapshot(device["id"])
            else:
                device.pop("helper", None)

    def _config(self) -> dict[str, Any]:
        if self.shared_root is not None:
            try:
                if devices_path().resolve().is_relative_to(self.shared_root.resolve()):
                    return {}
            except (OSError, RuntimeError):
                return {}
        config = local_devices().get("helpers")
        return {k.lower().rstrip("."): v for k, v in config.items()} if isinstance(config, dict) else {}

    def _refresh(self) -> None:
        entries = self._config()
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

    async def _update(self, transport: httpx.AsyncHTTPTransport, key: str, pair: Pair | None,
                      addresses: DeviceAddresses) -> None:
        previous = self.samples.get(key, {})
        try:
            if pair is None or (not pair.ip.is_loopback and pair.ip not in addresses.get(key, set())):
                raise ValueError
            private = _private_request.set(True)
            try:
                sample = await read_snapshot(transport, pair)
            finally:
                _private_request.reset(private)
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
                slots = asyncio.Semaphore(CONCURRENCY)
                limits = httpx.Limits(max_connections=CONCURRENCY)
                async with httpx.AsyncHTTPTransport(trust_env=False, limits=limits) as transport:
                    # Only concurrent callers share a status lookup. Recheck
                    # membership when queued requests get a connection slot.
                    lookup: asyncio.Task[DeviceAddresses] | None = None

                    async def update(key: str, pair: Pair | None) -> None:
                        nonlocal lookup
                        async with slots:
                            addresses = {}
                            if pair and not pair.ip.is_loopback:
                                if lookup is None or lookup.done():
                                    lookup = asyncio.create_task(asyncio.to_thread(_current_addresses))
                                addresses = await lookup
                            if key in self.targets and self.targets[key] == pair:
                                await self._update(transport, key, pair, addresses)

                    await asyncio.gather(*(update(key, pair) for key, pair in self.targets.items()))
                self.next_poll = time.monotonic() + 2
                self._refresh()
            return {key: self.snapshot(key) for key in self.targets}
