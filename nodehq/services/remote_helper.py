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
ATTACH_TIMEOUT = 0.25
AUTH_TIMEOUT = 1.0
MAX_DISPATCH_DELAY = 0.05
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


@dataclass(frozen=True)
class Ownership:
    local: dict[str, Any]
    owners: AddressOwners
    checked_at: float

    def permits(self, pair: Pair) -> bool:
        return (current_id(self.local) is not None
                and current_id(self.owners.get(pair.ip, {})) == pair.stable_id)


def _current_addresses() -> Ownership | None:
    """Match the same stable IDs as fleet parsing, never LAN placeholder IPs."""
    try:
        status = tailscale.read_status()
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(status, dict) or status.get("BackendState") != "Running"
            or status.get("TUN") is not True):
        return None
    local, peers = status.get("Self"), status.get("Peer", {})
    if not isinstance(local, dict) or not isinstance(peers, dict):
        return None
    local_id = current_id(local)
    local_ips = listed_ips(local)
    if (not local_id or not local_ips or len(local_ips) != len(local["TailscaleIPs"])
            or any(ip.is_loopback or not allowed(ip) for ip in local_ips)):
        return None
    # Even an expired or anonymous record can make an address ambiguous.
    ids: Counter[str] = Counter()
    owners: dict[IPv4Address | IPv6Address, dict[str, Any] | None] = {}
    for node in (local, *peers.values()):
        if not isinstance(node, dict):
            return None
        if isinstance(node.get("ID"), str):
            ids[node["ID"].lower()] += 1
        for ip in listed_ips(node):
            owners[ip] = node if ip not in owners else None
    if ids[local_id.lower()] != 1 or any(owners[ip] is not local for ip in local_ips):
        return None
    unique = {ip: node for ip, node in owners.items()
              if node and isinstance(node.get("ID"), str) and ids[node["ID"].lower()] == 1}
    return Ownership(local, unique, time.monotonic())


Generation = tuple[Path, int, int, int, int, int]


def _generation() -> Generation:
    """Detect replacement, symlink retargeting and in-place changes during authorization."""
    path = devices_path()
    try:
        info = path.stat()
    except FileNotFoundError:
        return path, 0, 0, 0, 0, 0
    return path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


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
        self._reading: asyncio.Task[tuple[dict[str, Pair | None], Generation | None]] | None = None
        self._batch: asyncio.Task[None] | None = None
        self.next_poll = 0.0

    async def attach(self, devices: list[dict[str, Any]]) -> None:
        try:
            async with asyncio.timeout(ATTACH_TIMEOUT), self._config_lock:
                entries, _ = await self._read()
                self._attach(devices, entries)
        except TimeoutError:
            # The fleet is useful even if a configured share is unavailable.
            self._attach(devices, {})

    async def _read(self) -> tuple[dict[str, Pair | None], Generation | None]:
        # Cancellation cannot stop filesystem calls. Keep at most one in flight,
        # and never authorize a new request from a previous timed-out read.
        if self._reading and not self._reading.done():
            await asyncio.shield(self._reading)
        self._reading = asyncio.create_task(asyncio.to_thread(self._load))
        return await asyncio.shield(self._reading)

    def _load(self) -> tuple[dict[str, Pair | None], Generation | None]:
        try:
            generation = _generation()
            entries = self._config()
            if generation == _generation():
                return entries, generation
        except (OSError, RuntimeError):
            pass
        return {}, None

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
            config = read_devices(path).get("helpers")
            if not isinstance(config, dict) or not config:
                return {}
            roots = [root.resolve() for root in self.public_roots]
            resolved = path.resolve()
            if any(resolved.is_relative_to(root) for root in roots):
                return {}
        except (OSError, RuntimeError):
            return {}
        # A slow root check may have outlived the preliminary pairing.
        if roots:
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

    async def _refresh(self) -> Generation | None:
        async with self._config_lock:
            entries, generation = await self._read()
            self._apply(entries)
            return generation

    async def _authorize(self) -> Ownership | None:
        # Check both sides of the potentially slow pairing read. A final
        # metadata check must be fast and cannot extend the dispatch window.
        try:
            async with asyncio.timeout(AUTH_TIMEOUT):
                before = await asyncio.to_thread(_current_addresses)
            targets = self.targets
            generation = await self._refresh()
            if before is None or generation is None or self.targets is not targets:
                return None
            async with asyncio.timeout(AUTH_TIMEOUT):
                after = await asyncio.to_thread(_current_addresses)
                if (after is None or current_id(before.local) != current_id(after.local)
                        or listed_ips(before.local) != listed_ips(after.local)
                        or generation != await asyncio.to_thread(_generation)):
                    return None
            # Both observations must agree on the paired device.
            return Ownership(after.local, {
                ip: node for ip, node in after.owners.items()
                if current_id(node) == current_id(before.owners.get(ip, {}))
            }, after.checked_at)
        except (TimeoutError, OSError, RuntimeError):
            return None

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
        if sample["state"] == "live":
            age = time.time() - sample["timestamp"]
            if abs(age) >= MAX_AGE:
                return {**sample, "state": "stale"}
            return {**sample, "fresh_ms": int((MAX_AGE - max(0, age)) * 1000)}
        return sample

    async def _update(self, transport: httpx.AsyncHTTPTransport, key: str, pair: Pair | None,
                      ownership: Ownership | None) -> None:
        previous = self.samples.get(key, {})
        try:
            if pair is None:
                raise ValueError
            if not pair.ip.is_loopback and (
                ownership is None or not ownership.permits(pair)
                or time.monotonic() - ownership.checked_at > MAX_DISPATCH_DELAY
            ):
                raise ValueError
            private = _private_request.set(True)
            try:
                sample = await read_snapshot(transport, pair)
            finally:
                _private_request.reset(private)
            if abs(time.time() - sample["timestamp"]) >= MAX_AGE:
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
            pending: dict[bool, asyncio.Task[Ownership | None]] = {}

            async def revalidate(remote: bool) -> Ownership | None:
                # Only coalesce callers queued before verification began.
                del pending[remote]
                if remote:
                    return await self._authorize()
                await self._refresh()
                return None

            async def update(key: str, pair: Pair | None) -> None:
                async with slots:
                    ownership = None
                    if pair:
                        remote = not pair.ip.is_loopback
                        if remote not in pending:
                            pending[remote] = asyncio.create_task(revalidate(remote))
                        ownership = await pending[remote]
                    if key in self.targets and self.targets[key] == pair:
                        await self._update(transport, key, pair, ownership)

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
        if self._reading and not self._reading.done():
            self._reading.cancel()
            await asyncio.gather(self._reading, return_exceptions=True)
