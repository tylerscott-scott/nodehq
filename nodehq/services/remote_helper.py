"""Server-only pairings and last-good readings for the Live device cards."""

from __future__ import annotations

import asyncio
import functools
from concurrent.futures import Future, ThreadPoolExecutor
import json
import socket
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import h11

from nodehq.devices import DeviceSnapshot, Generation, device_generation as _generation, devices_path, read_devices
from nodehq.helper import address, allowed, current_id, listed_ips, valid_token
from nodehq.helper.metrics import NETWORK_FIELDS, rate, valid_value
from nodehq.helper.readings import FIELDS, validate_health
from nodehq.services.updates import validate_updates
from nodehq.services import fleet, tailscale
from nodehq.services.metrics_history import MetricsHistory, counter_point

MAX_BYTES = 4096
MAX_AGE = 30
TIMEOUT = 1.5
POLL_DEADLINE = 2.5
REDISCOVERY_INTERVAL = 5.0
ATTACH_TIMEOUT = 0.25
AUTH_TIMEOUT = 1.0
MAX_DISPATCH_DELAY = 0.05
CONCURRENCY = 16
METRICS = ("cpu_pct", "ram", "gpu_pct", "disk")
AddressOwners = dict[IPv4Address | IPv6Address, dict[str, Any]]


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
    base = {"version", "timestamp", "reasons", *METRICS}
    if (not isinstance(data, dict) or data.keys() - {"updates"} - set(NETWORK_FIELDS) not in (base, base | FIELDS)
            or type(data["version"]) is not int or data["version"] != 1
            or type(data["timestamp"]) not in (int, float)
            or not 0 < data["timestamp"] < 2**53):
        raise ValueError
    missing = {key: "unavailable" for key in METRICS if data[key] is None}
    if data["reasons"] != missing:
        raise ValueError
    if any(not valid_value(key, data[key]) for key in METRICS if key not in missing):
        raise ValueError
    sample = {key: data[key] for key in (*METRICS, "timestamp")}
    if "smart_status" in data:
        sample.update(validate_health(data))
    for key in NETWORK_FIELDS:
        if key in data:
            sample[key] = rate(data[key])
    updates = validate_updates(data.get("updates"), data["timestamp"])
    if updates is not None:
        sample["updates"] = updates
    return sample


@dataclass(frozen=True)
class Ownership:
    local: dict[str, Any]
    owners: AddressOwners
    checked_at: float

    def permits(self, pair: Pair) -> bool:
        return (current_id(self.local) is not None
                and current_id(self.owners.get(pair.ip, {})) == pair.stable_id)

    def still_permits(self, pair: Pair, earlier: Ownership) -> bool:
        return (earlier.permits(pair) and self.permits(pair)
                and current_id(earlier.local) == current_id(self.local)
                and listed_ips(earlier.local) == listed_ips(self.local))


def _current_addresses() -> Ownership | None:
    """Match the same stable IDs as fleet parsing, never LAN placeholder IPs."""
    try:
        status = tailscale.read_status()
        checked_at = time.monotonic()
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
    return Ownership(local, unique, checked_at)


Verification = tuple[Generation | None, Ownership | None, Ownership | None]


def _check_route(writer: asyncio.StreamWriter, pair: Pair, port: int,
                 before: Ownership, after: Ownership) -> None:
    local = listed_ips(after.local)
    if not after.still_permits(pair, before):
        raise ValueError
    # Inspect the established connection, not the configured destination or
    # a bound source that could mask the OS choosing a conflicting route.
    sock = writer.get_extra_info("socket")
    if sock is None:
        raise ValueError
    source, peer = sock.getsockname(), sock.getpeername()
    if not source or not peer or len(peer) < 2:
        raise ValueError
    source_ip = address(source[0])
    if (source_ip.version != pair.ip.version or source_ip not in local
            or address(peer[0]) != pair.ip or peer[1] != port):
        raise ValueError


async def read_snapshot(reader: asyncio.StreamReader, protocol: h11.Connection) -> dict[str, Any]:
    """Accept one uncompressed JSON response, including chunked HTTP/1.1."""
    body = bytearray()
    while True:
        event = protocol.next_event()
        if event is h11.NEED_DATA:
            protocol.receive_data(await reader.read(MAX_BYTES + 1))
        elif isinstance(event, h11.Response):
            headers = dict(event.headers)
            media = headers.get(b"content-type", b"").split(b";")[0].strip().lower()
            if (event.status_code != 200 or media != b"application/json"
                    or len(headers) != len(event.headers)
                    or headers.get(b"content-encoding", b"identity") != b"identity"
                    or int(headers.get(b"content-length", b"0")) > MAX_BYTES):
                raise ValueError
        elif isinstance(event, h11.Data):
            if len(body) + len(event.data) > MAX_BYTES:
                raise ValueError
            body.extend(event.data)
        elif isinstance(event, h11.EndOfMessage):
            return validate(json.loads(body.decode("utf-8")))
        else:
            raise ValueError


CONFIG_WORKERS = 2


class HelperStats:
    """One cache per app. Fleet requests only look up state, never wait for I/O to a peer."""

    def __init__(self, shared_root: Path | None = None, static_root: Path | None = None,
                 *, history: MetricsHistory | None = None) -> None:
        self.history = history
        self._identities: dict[str, tuple[str, str]] = {}
        self._history_ids: dict[str, str] = {}
        self.public_roots = [root for root in (shared_root, static_root) if root is not None]
        self.names: dict[str, tuple[str, ...]] = {}
        self.targets: dict[str, Pair | None] = {}
        self.suspended = False
        self._suspension_epoch = 0
        self._pair_generations: dict[str, object] = {}
        self.samples: dict[str, dict[str, Any]] = {}
        self._epoch = uuid4().hex
        self._sequence = 0
        self.discovery_available = True
        self._discovery = object()
        self._next_discovery = 0.0
        self._raw_timestamps: dict[str, float] = {}
        self._config_lock = asyncio.Lock()
        # Config reads run on their own small pool. A stalled filesystem call
        # keeps its slot until it really finishes, so repeated stalls cannot
        # occupy the default executor that uploads and the terminal use.
        self._config_pool = ThreadPoolExecutor(max_workers=CONFIG_WORKERS, thread_name_prefix="nodehq-config")
        self._config_jobs: set[asyncio.Future[Any]] = set()
        self._config_threads: set[Future[Any]] = set()
        self._reading: asyncio.Task[tuple[dict[str, Pair | None], Generation | None]] | None = None
        self._validation: asyncio.Task[Generation] | None = None
        self._batch: asyncio.Task[None] | None = None
        self.next_poll = 0.0


    async def config_call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Run a blocking configuration read on the bounded config pool."""
        self._config_jobs = {job for job in self._config_jobs if not job.done()}
        self._config_threads = {job for job in self._config_threads if not job.done()}
        if len(self._config_threads) >= CONFIG_WORKERS:
            raise TimeoutError("configuration reader busy")
        # Cancelling the asyncio waiter does not stop a running thread.
        # Track the executor's future until the underlying work actually ends.
        loop = asyncio.get_running_loop()
        job = self._config_pool.submit(functools.partial(fn, *args, **kwargs))
        self._config_threads.add(job)
        waiter = asyncio.wrap_future(job, loop=loop)
        self._config_jobs.add(waiter)
        return await waiter

    def begin_discovery(self) -> object:
        """Reserve the inventory update before starting the blocking status lookup."""
        self._discovery = object()
        return self._discovery

    async def _rediscover(self) -> None:
        # One attempt per app, inside the shared poll batch. Do not depend on
        # the browser that observed the outage remaining open to retry it.
        if (self.discovery_available or time.monotonic() < self._next_discovery
                or not any(pair and not pair.ip.is_loopback for pair in self.targets.values())):
            return
        self._next_discovery = time.monotonic() + REDISCOVERY_INTERVAL
        discovery = self._discovery
        try:
            async with asyncio.timeout(POLL_DEADLINE):
                inventory, snapshot = await self.config_call(fleet.get_fleet_status, wol_allowlist=())
        except TimeoutError:
            return
        if inventory["tailnet"] != "unavailable" and snapshot is not None:
            await self.attach(inventory["devices"], discovery=discovery, snapshot=snapshot)

    async def attach(self, devices: list[dict[str, Any]], *, discovery_available: bool = True,
                     discovery: object | None = None, snapshot: DeviceSnapshot | None = None) -> dict[str, Any]:
        """Attach readings and return the fleet's recovery metadata."""
        for device in devices:
            device.pop("helper", None)
        if discovery is not None and discovery is not self._discovery:
            return {"helpers_pending": True}
        # Also invalidate a background lookup started during this request.
        discovery = self.begin_discovery()
        if not discovery_available and self.discovery_available:
            self.discovery_available = False
            self._next_discovery = time.monotonic() + REDISCOVERY_INTERVAL
            self.next_poll = 0
            for key, pair in self.targets.items():
                if pair and not pair.ip.is_loopback:
                    self.samples[key] = {**self.samples[key], "state": "offline"}
        try:
            async with asyncio.timeout(ATTACH_TIMEOUT), self._config_lock:
                # A completed validation can predate this inventory. Standalone
                # callers without an inventory must take their own observation.
                observed = snapshot.generation if snapshot else None
                if observed is None and self._validation is not None and self._validation.done():
                    try:
                        observed = await self.config_call(_generation)
                    except (OSError, RuntimeError):
                        return {"helpers_pending": True}
                entries, generation = await self._read(snapshot=snapshot)
                if observed is not None and generation != observed:
                    return {"helpers_pending": True}
                # Another discovery may have started while waiting for the lock or disk.
                if generation is not None and discovery is self._discovery:
                    if discovery_available and not self.discovery_available:
                        self.discovery_available = True
                        self.next_poll = 0
                    return self._attach(devices, entries)
        except TimeoutError:
            if discovery is self._discovery and self.history is not None:
                self._apply(None)
        # An inconclusive read affects this response only. It cannot unpair
        # devices or authorize a poll, which always reads the config again.
        return {"helpers_pending": True}

    async def _read(self, *, snapshot: DeviceSnapshot | None) -> tuple[dict[str, Pair | None], Generation | None]:
        """Only the display path can reuse an unfinished check."""
        # A timeout can interrupt either step. Reuse the same validation
        # until it finishes, even when stat itself exceeds ATTACH_TIMEOUT.
        if self._reading is not None and not self._reading.cancelled():
            entries, generation = await asyncio.shield(self._reading)
            if generation is not None:
                if self._validation is None or self._validation.cancelled():
                    self._validation = asyncio.create_task(
                        asyncio.wait_for(self.config_call(_generation), AUTH_TIMEOUT)
                    )
                try:
                    current = await asyncio.shield(self._validation)
                except (OSError, RuntimeError):
                    current = None
                self._validation = self._reading = None
                if generation == current:
                    return entries, generation
        # A slow display check may span responses, but cannot own the slot forever.
        self._reading = asyncio.create_task(self._display_read(snapshot))
        result = await asyncio.shield(self._reading)
        self._reading = None
        return result

    async def _display_read(self, snapshot: DeviceSnapshot | None) -> tuple[dict[str, Pair | None], Generation | None]:
        try:
            async with asyncio.timeout(AUTH_TIMEOUT):
                return await self.config_call(self._load, snapshot)
        except TimeoutError:
            return {}, None

    def _load(self, snapshot: DeviceSnapshot | None = None) -> tuple[dict[str, Pair | None], Generation | None]:
        try:
            if snapshot is None:
                generation = _generation()
                entries = self._config()
            else:
                generation = snapshot.generation
                entries = self._pairings(generation.path, snapshot.config.get("helpers"))
            if generation == _generation():
                return entries, generation
        except (OSError, RuntimeError, ValueError):
            pass
        return {}, None

    def invalidate_changed_devices(self, devices: list[dict[str, Any]]) -> None:
        # Discovery can revoke ownership even while the private file is
        # unreadable. It may never grant a pairing without validation.
        current = {d["id"]: ("host" if d.get("is_self") else
                             "lan" if d.get("status") == "not_joined" else "peer",
                             d.get("_stable_id", d["id"]))
                   for d in devices if d.get("history_available", True)}
        for key, identity in list(self._identities.items()):
            if current.get(key) != identity:
                self._forget(key)
                self.targets.pop(key, None)
                self._history_ids.pop(key, None)
                self._identities.pop(key)

    def _attach(self, devices: list[dict[str, Any]], entries: dict[str, Pair | None]) -> dict[str, Any]:
        ids: dict[str, list[str]] = defaultdict(list)
        lan_ids: dict[str, list[str]] = defaultdict(list)
        hosts: dict[str, list[str]] = defaultdict(list)
        names = {}
        for device in devices:
            device_id = device["id"]
            key = device_id.lower()
            lan = (device.get("lan_id") or "").lower()
            host = (device.get("hostname") or "").lower().rstrip(".")
            short = host.split(".")[0]
            ids[key].append(device_id)
            if lan:
                lan_ids[lan].append(device_id)
            for name in {host, short}:
                hosts[name].append(device_id)
            names[device_id] = (key, lan, host, short)

        # During an outage a LAN placeholder may be an alias of an already
        # paired device. Reserve those keys before assigning fallback owners.
        retained = {} if self.discovery_available else {
            key: self.names[key] for key in self.targets if key not in names
        }
        reserved = {alias for aliases in retained.values() for alias in aliases}
        owners = hosts | lan_ids | ids
        self.names = retained | {
            device_id: tuple(k for k in keys if k and k not in reserved and owners[k] == [device_id])
            for device_id, keys in names.items() if len(ids[device_id.lower()]) == 1
        }
        if self.discovery_available:
            identities = {}
            for device in devices:
                key = device["id"]
                if key not in self.names or not device.get("history_available", True):
                    device["history_available"] = False
                    continue
                role = "host" if device.get("is_self") else "lan" if device.get("status") == "not_joined" else "peer"
                identities[key] = (role, device.get("_stable_id", key))
            for key in self._identities.keys() | self.targets.keys():
                if key not in self.names or self._identities.get(key) != identities.get(key):
                    self._forget(key)
                    self.targets.pop(key, None)
                    self._history_ids.pop(key, None)
            self._identities = identities
        self._apply(entries)
        for device in devices:
            key = device["id"]
            if not self.discovery_available:
                device["history_available"] = False
            elif key in self._identities:
                if key not in self._history_ids:
                    self._history_ids[key] = uuid4().hex
                device["history_identity"] = self._history_ids[key]
            if device["id"] in self.targets:
                device["helper"] = self.snapshot(device["id"])
        if self.discovery_available:
            return {}
        # Keep the fallback fleet authoritative for actions. Only previously
        # discovered, still paired IDs can carry a read-only observation.
        resolved = {self.targets.get(key) for key in names}
        return {
            "discovery_pending": any(pair and (not pair.ip.is_loopback or pair not in resolved)
                                     for pair in entries.values()),
            "retained_helpers": {
                key: {**self.samples[key], "state": "offline"} for key in retained if key in self.targets
            },
        }

    def _config(self) -> dict[str, Pair | None]:
        def helpers(path: Path) -> dict[str, Any]:
            data = read_devices(path)
            if not isinstance(data.get("helpers", {}), dict):
                raise OSError("Cannot read helper configuration")
            return data.get("helpers", {})

        path = devices_path()
        if self.public_roots and not path.is_file():
            return {}
        try:
            config = helpers(path)
        except (FileNotFoundError, NotADirectoryError):
            return {}
        return self._pairings(path, config)

    def _pairings(self, path: Path, config: Any) -> dict[str, Pair | None]:
        if config is not None and not isinstance(config, dict):
            raise ValueError
        if not config:
            return {}
        roots = [root.resolve() for root in self.public_roots]
        resolved = path.resolve()
        if any(resolved.is_relative_to(root) for root in roots):
            return {}
        # _load checks the file generation again after resolving the roots.
        # Card lookup is case-insensitive. Keep the original opaque ID for
        # authorization and never pick between colliding configuration keys.
        entries: dict[str, Pair | None] = {}
        for name, value in config.items():
            key = name.lower().rstrip(".")
            entries[key] = None if key in entries else pairing(value, name)
        return entries

    async def _refresh(self) -> Generation | None:
        # The worker only computes a result. On timeout release the lock and
        # abandon that result, even if the filesystem call finishes much later.
        try:
            async with asyncio.timeout(AUTH_TIMEOUT), self._config_lock:
                # Always read independently before a dispatch. A display
                # result can neither authorize it nor reverse a newer change.
                epoch = self._suspension_epoch
                entries, generation = await self.config_call(self._load)
                if generation is None or epoch != self._suspension_epoch:
                    return None
                pending = self._reading
                if pending and pending.done() and not pending.cancelled() and pending.result() != (entries, generation):
                    self._reading = None
                    if self._validation:
                        self._validation.cancel()
                        await asyncio.gather(self._validation, return_exceptions=True)
                        self._validation = None
                self._apply(entries)
                return generation
        except TimeoutError:
            return None

    async def _verify(self, remote: bool, connected: bool) -> Verification:
        if not remote:
            return await self._refresh(), None, None
        # Bracket a potentially slow config read, then take a fresh snapshot
        # and check the file generation at both connection boundaries.
        initial = None
        try:
            if not connected:
                async with asyncio.timeout(AUTH_TIMEOUT):
                    initial = await asyncio.to_thread(_current_addresses)
            generation = await self._refresh()
            if generation is None:
                return None, None, None
            async with asyncio.timeout(AUTH_TIMEOUT):
                ownership = await asyncio.to_thread(_current_addresses)
                if generation != await self.config_call(_generation):
                    return None, None, None
        except (TimeoutError, OSError, RuntimeError):
            return None, None, None
        return generation, initial, ownership

    def _new_series(self) -> str:
        # Order generations within this server lifetime, independent of
        # device clocks, request start times and private pairing material.
        self._sequence += 1
        return f"{self._epoch}:{self._sequence}"

    @staticmethod
    def _resolve(names: dict[str, tuple[str, ...]], entries: dict[str, Pair | None]) -> dict[str, Pair | None]:
        targets = {}
        for device_id, keys in names.items():
            for key in keys:
                if key in entries:
                    pair = entries[key]
                    # Hostnames and LAN aliases can be reassigned. A remote
                    # token must be configured under the stable ID itself.
                    if pair and not pair.ip.is_loopback and key != device_id.lower():
                        pair = None
                    targets[device_id] = pair
                    break
        return targets

    def _forget(self, key: str) -> None:
        self._pair_generations.pop(key, None)
        self.samples.pop(key, None)
        self._raw_timestamps.pop(key, None)
        if self.history is not None:
            self.history.forget(key)

    def _apply(self, entries: dict[str, Pair | None] | None) -> None:
        if entries is None:
            self.suspended = True
            self._suspension_epoch += 1
            self._pair_generations.clear()
            self.next_poll = 0
            return

        targets = self._resolve(self.names, entries)
        if not self.suspended and targets == self.targets:
            return
        self.suspended = False
        for key, pair in self.targets.items():
            if key not in targets or targets[key] != pair:
                self._forget(key)
        # Re-adding the same URL and credentials still starts a new pairing.
        for key in targets:
            if key not in self.samples:
                self.samples[key] = {"state": "pending", "series": self._new_series()}
            if not self.suspended:
                self._pair_generations.setdefault(key, object())
        self.targets = targets
        self.next_poll = 0

    def snapshot(self, key: str) -> dict[str, Any]:
        sample = self.samples[key]
        if sample["state"] == "live":
            age = time.time() - sample["timestamp"]
            if abs(age) >= MAX_AGE:
                return {**sample, "state": "stale"}
            return {**sample, "fresh_ms": int((MAX_AGE - max(0, age)) * 1000)}
        return sample

    async def _request(self, key: str, pair: Pair,
                       verify: Callable[[bool, bool], Awaitable[Verification]]) -> dict[str, Any]:
        pairing_generation = self._pair_generations[key]
        remote = not pair.ip.is_loopback
        # One numeric connection per request. No redirects, proxies, connection
        # reuse or trace logging of potentially reflected response headers.
        url = urlsplit(pair.url)
        port = url.port or 80
        protocol = h11.Connection(h11.CLIENT)
        request = protocol.send(h11.Request(method="GET", target="/metrics", headers=[
            ("Host", url.netloc), ("Accept-Encoding", "identity"), ("Connection", "close"),
            ("Authorization", f"Bearer {pair.token}"), ("X-NodeHQ-Network", "1"), ("X-NodeHQ-Hardware", "1"),
            ("X-NodeHQ-Updates", "1"),
        ]))
        protocol.send(h11.EndOfMessage())
        generation, initial, before = await verify(remote, False)
        if (generation is None or self.targets.get(key) != pair
                or self._pair_generations.get(key) is not pairing_generation):
            raise ValueError
        async with asyncio.timeout(TIMEOUT):
            if remote and (not self.discovery_available or initial is None or before is None
                           or not before.still_permits(pair, initial)
                           or time.monotonic() - before.checked_at > MAX_DISPATCH_DELAY):
                raise ValueError
            reader, writer = await asyncio.open_connection(
                str(pair.ip), port, family=socket.AF_INET6 if pair.ip.version == 6 else socket.AF_INET,
                flags=socket.AI_NUMERICHOST,
            )
            try:
                current, _, after = await verify(remote, True)
                if (current != generation or self.targets.get(key) != pair
                        or self._pair_generations.get(key) is not pairing_generation):
                    raise ValueError
                if remote:
                    if not self.discovery_available or before is None or after is None:
                        raise ValueError
                    _check_route(writer, pair, port, before, after)
                    if time.monotonic() - after.checked_at > MAX_DISPATCH_DELAY:
                        raise ValueError
                # No yield or reconnect between authorization and the first write.
                writer.write(request)
                await writer.drain()
                return await read_snapshot(reader, protocol)
            finally:
                writer.close()

    async def _poll_once(self) -> None:
        await self._rediscover()
        if self.suspended:
            async with self._config_lock:
                try:
                    entries, generation = await self._read(snapshot=None)
                except TimeoutError:
                    return
                if generation is None:
                    return
                self._apply(entries)
        if await self._refresh() is None:
            if self.history is not None:
                self._apply(None)
            for key, sample in self.samples.items():
                if sample["state"] != "pending":
                    self.samples[key] = {**sample, "state": "offline"}
            return
        if not self.discovery_available and self.history is not None:
            # The fallback inventory cannot authorize retained peer samples.
            # Keep an unsampled replacement pending until discovery recovers.
            return
        if not self.targets or time.monotonic() < self.next_poll:
            return

        slots = asyncio.Semaphore(CONCURRENCY)
        pending: dict[tuple[bool, bool], asyncio.Task[Verification]] = {}

        async def check(remote: bool, connected: bool) -> Verification:
            # Only share work with callers waiting before this check started.
            del pending[remote, connected]
            return await self._verify(remote, connected)

        async def verify(remote: bool, connected: bool) -> Verification:
            if (remote, connected) not in pending:
                pending[remote, connected] = group.create_task(check(remote, connected))
            return await asyncio.shield(pending[remote, connected])

        async def update(key: str, pair: Pair | None, generation: object) -> None:
            async with slots:
                if self._pair_generations.get(key) is not generation:
                    return
                previous = self.samples[key]
                raw_ts: float | None = None
                now = 0.0
                try:
                    if pair is None or (not self.discovery_available and not pair.ip.is_loopback):
                        raise ValueError
                    fetched = await self._request(key, pair, verify)
                    now = time.time()
                    raw_ts = fetched["timestamp"]
                    last = previous.get("timestamp", 0)
                    clock_rollback = last > now + MAX_AGE
                    if abs(now - raw_ts) >= MAX_AGE:
                        sample = {**previous, "state": "stale"}
                    else:
                        if not clock_rollback and raw_ts == self._raw_timestamps.get(key) and "timestamp" in previous:
                            normalized_ts = previous["timestamp"]
                        else:
                            normalized_ts = min(now, raw_ts)
                        if normalized_ts < last and not clock_rollback:
                            return
                        # A clock rollback invalidates the old ordering only
                        # once we have a current reading to replace it.
                        sample = {
                            **fetched,
                            "timestamp": normalized_ts,
                            "state": "live",
                            "series": self._new_series() if clock_rollback else previous["series"],
                        }
                except (h11.ProtocolError, OSError, TimeoutError, ValueError, RecursionError):
                    sample = {**previous, "state": "offline"}
                if self._pair_generations.get(key) is generation and self.samples.get(key) is previous:
                    self.samples[key] = sample
                    if sample["state"] == "live" and raw_ts is not None:
                        self._raw_timestamps[key] = raw_ts
                        if (self.history is not None and key in self._identities
                                and (sample["timestamp"] != previous.get("timestamp")
                                     or sample["series"] != previous["series"])):
                            if sample["series"] != previous["series"]:
                                self.history.forget(key)
                            self.history.record(key, counter_point(sample, now=now))

        initial = self.targets
        async with asyncio.TaskGroup() as group:
            for key, pair in initial.items():
                group.create_task(update(key, pair, self._pair_generations[key]))
        if not self.suspended and initial is self.targets:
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
        if self.suspended:
            return {}
        result = {key: self.snapshot(key) for key in self.targets}
        if not self.discovery_available and self.history is not None:
            # Keep the internal pairing pending while its public card is offline.
            return {key: {**sample, "state": "offline"} for key, sample in result.items()}
        return result

    async def close(self) -> None:
        if self._batch and not self._batch.done():
            self._batch.cancel()
            await asyncio.gather(self._batch, return_exceptions=True)
        self._config_pool.shutdown(wait=False, cancel_futures=True)
        pending = [job for job in self._config_jobs if not job.done()]
        if pending:
            await asyncio.wait(pending, timeout=AUTH_TIMEOUT)
        for task in (self._reading, self._validation):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
