"""Server-only pairings and last-good readings for the Live device cards."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter, defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from nodehq.devices import devices_path, read_devices
from nodehq.helper import address, allowed, current_id, listed_ips, valid_token
from nodehq.helper.metrics import valid_value
from nodehq.services import tailscale

MAX_BYTES = 4096
MAX_AGE = 30
TIMEOUT = 1.5
POLL_DEADLINE = 2.5
CONCURRENCY = 16
METRICS = ("cpu_pct", "ram", "gpu_pct", "disk")
AddressOwners = dict[IPv4Address | IPv6Address, dict[str, Any]]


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
    stable_id: str = ""


def pairing(config: Any, stable_id: str = "") -> Pair | None:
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
        return Pair(f"http://{host}:{url.port or 80}/metrics", ip, config["token"],
                    "" if ip.is_loopback else stable_id)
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


def _current_addresses() -> AddressOwners:
    """Match the same stable IDs as fleet parsing, never LAN placeholder IPs."""
    try:
        status = tailscale.read_status()
    except (OSError, ValueError, RecursionError):
        return {}
    if (not isinstance(status, dict) or status.get("BackendState") != "Running"
            or status.get("TUN") is not True):
        return {}
    local, peers = status.get("Self"), status.get("Peer", {})
    if not isinstance(local, dict) or not isinstance(peers, dict):
        return {}
    # Even an expired or anonymous record can make an address ambiguous.
    ids: Counter[str] = Counter()
    owners: dict[IPv4Address | IPv6Address, dict[str, Any] | None] = {}
    for node in (local, *peers.values()):
        if not isinstance(node, dict):
            return {}
        if isinstance(node.get("ID"), str):
            ids[node["ID"].lower()] += 1
        for ip in listed_ips(node):
            owners[ip] = node if ip not in owners else None
    # Keep the record until dispatch so expiry is evaluated after any
    # filesystem delay, even if the status lookup was shared.
    return {ip: node for ip, node in owners.items()
            if node and isinstance(node.get("ID"), str) and ids[node["ID"].lower()] == 1}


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

    def __init__(self, shared_root: Path | None = None, static_root: Path | None = None) -> None:
        self.public_roots = [root for root in (shared_root, static_root) if root is not None]
        self.names: dict[str, tuple[str, ...]] = {}
        self.targets: dict[str, Pair | None] = {}
        self.samples: dict[str, dict[str, Any]] = {}
        self._config_lock = asyncio.Lock()
        self._batch: asyncio.Task[None] | None = None
        self.next_poll = 0.0

    async def attach(self, devices: list[dict[str, Any]]) -> None:
        async with self._config_lock:
            entries = await asyncio.to_thread(self._config)
            self._attach(devices, entries)

    def _attach(self, devices: list[dict[str, Any]], entries: dict[str, Pair | None]) -> None:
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
        self._apply(entries)
        for device in devices:
            if device["id"] in self.targets:
                device["helper"] = self.snapshot(device["id"])
            else:
                device.pop("helper", None)

    def _config(self) -> dict[str, Pair | None]:
        path = devices_path()
        try:
            if self.public_roots and not path.is_file():
                return {}
            roots = [root.resolve() for root in self.public_roots]
            resolved = path.resolve()
            if any(resolved.is_relative_to(root) for root in roots):
                return {}
        except (OSError, RuntimeError):
            return {}
        # Resolve potentially slow roots before reading the pairing itself.
        config = read_devices(resolved).get("helpers")
        if not isinstance(config, dict) or not config:
            return {}
        # Card lookup is case-insensitive. Keep the original opaque ID for
        # authorization and never pick between colliding configuration keys.
        entries: dict[str, Pair | None] = {}
        for name, value in config.items():
            key = name.lower().rstrip(".")
            entries[key] = None if key in entries else pairing(value, name)
        return entries

    async def _refresh(self) -> None:
        async with self._config_lock:
            self._apply(await asyncio.to_thread(self._config))

    def _apply(self, entries: dict[str, Pair | None]) -> None:
        targets = {}
        for device_id, keys in self.names.items():
            for key in keys:
                if key in entries:
                    pair = entries[key]
                    # Hostnames and LAN aliases can be reassigned. A remote
                    # token must be configured under the stable ID itself.
                    if pair and not pair.ip.is_loopback and key != device_id.lower():
                        pair = None
                    targets[device_id] = pair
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
                      addresses: AddressOwners) -> None:
        previous = self.samples.get(key, {})
        try:
            if pair is None:
                raise ValueError
            if not pair.ip.is_loopback and current_id(addresses.get(pair.ip, {})) != pair.stable_id:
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

    async def _poll_once(self) -> None:
        await self._refresh()
        if not self.targets or time.monotonic() < self.next_poll:
            return

        slots = asyncio.Semaphore(CONCURRENCY)
        limits = httpx.Limits(max_connections=CONCURRENCY)
        async with httpx.AsyncHTTPTransport(trust_env=False, limits=limits) as transport:
            lookup: asyncio.Task[AddressOwners] | None = None
            pending: asyncio.Task[None] | None = None

            async def revalidate() -> None:
                # Coalesce only callers already waiting when the read starts.
                # A later arrival always gets a new read after its own delay.
                nonlocal pending
                pending = None
                await self._refresh()

            async def update(key: str, pair: Pair | None) -> None:
                nonlocal lookup, pending
                async with slots:
                    addresses = {}
                    if pair and not pair.ip.is_loopback:
                        if lookup is None or lookup.done():
                            lookup = asyncio.create_task(asyncio.to_thread(_current_addresses))
                        addresses = await lookup
                    # A queue delay or daemon lookup may outlive a pairing.
                    # No suspension between this check and request dispatch.
                    if pair:
                        if pending is None:
                            pending = asyncio.create_task(revalidate())
                        await pending
                    if key in self.targets and self.targets[key] == pair:
                        await self._update(transport, key, pair, addresses)

            initial = self.targets
            async with asyncio.TaskGroup() as group:
                for key, pair in initial.items():
                    group.create_task(update(key, pair))
        if initial == self.targets:
            self.next_poll = time.monotonic() + 2
        await self._refresh()

    async def poll(self) -> dict[str, dict[str, Any]]:
        # The app owns one refresh. A slow fleet or disconnected browser
        # must not cancel queued work, start a duplicate batch or hold a lock.
        if self._batch is None or self._batch.done():
            self._batch = asyncio.create_task(self._poll_once())
        batch = self._batch
        done, _ = await asyncio.wait({batch}, timeout=POLL_DEADLINE)
        if done:
            batch.result()
        return {key: self.snapshot(key) for key in self.targets}

    async def close(self) -> None:
        if self._batch and not self._batch.done():
            self._batch.cancel()
            await asyncio.gather(self._batch, return_exceptions=True)
