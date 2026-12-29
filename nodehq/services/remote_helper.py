"""Server-only pairings and last-good readings for the Live device cards."""

from __future__ import annotations

import asyncio
import json
import socket
import stat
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

from nodehq.devices import devices_path, read_devices
from nodehq.helper import address, allowed, current_id, listed_ips, valid_token
from nodehq.helper.metrics import NETWORK_FIELDS, rate, valid_value
from nodehq.services import tailscale
from nodehq.services.metrics_history import MetricsHistory, counter_point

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
    if (not isinstance(data, dict)
            or data.keys() - set(NETWORK_FIELDS) != {"version", "timestamp", "reasons", *METRICS}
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
    for key in NETWORK_FIELDS:
        if key in data:
            sample[key] = rate(data[key])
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


Generation = tuple[Path, int, int, int, int, int]


def _generation() -> Generation:
    """Detect replacement, symlink retargeting and in-place changes during authorization."""
    path = devices_path()
    try:
        info = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return path, 0, 0, 0, 0, 0
    return path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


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
        self._pair_generations: dict[str, object] = {}
        self._attachment = 0
        self._offline_samples: dict[str, dict[str, Any]] = {}
        self.samples: dict[str, dict[str, Any]] = {}
        self.discovery_available = True
        self._raw_timestamps: dict[str, float] = {}
        self._config_lock = asyncio.Lock()
        self._reading: asyncio.Task[tuple[dict[str, Pair | None], Generation | None]] | None = None
        self._batch: asyncio.Task[None] | None = None
        self.next_poll = 0.0

    async def attach(self, devices: list[dict[str, Any]], *, discovery_available: bool = True) -> bool:
        """Return whether the pairing configuration was conclusively read."""
        self._attachment += 1
        attachment = self._attachment
        if not discovery_available:
            # Invalidate outstanding work before yielding to a config read.
            self.discovery_available = False
            self._offline_samples = {}
            self._apply(None)
            for key, sample in self.samples.items():
                self.samples[key] = {**sample, "state": "offline"}
        try:
            async with asyncio.timeout(ATTACH_TIMEOUT), self._config_lock:
                entries, generation = await self._read()
        except TimeoutError:
            # The fleet is useful even if a configured share is unavailable.
            entries, generation = {}, None
        if attachment != self._attachment:
            return False
        self._attach(devices, entries if generation is not None else None, discovery_available)
        return generation is not None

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
        except (OSError, RuntimeError, ValueError):
            pass
        return {}, None

    def _attach(self, devices: list[dict[str, Any]], entries: dict[str, Pair | None] | None,
                discovery_available: bool) -> None:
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
        unique_names = {
            device_id: tuple(k for k in keys if k and owners[k] == [device_id])
            for device_id, keys in names.items() if len(ids[device_id.lower()]) == 1
        }
        if not discovery_available:
            # Reconcile against the last complete inventory without granting
            # dispatch permission to any retained or replacement pairing.
            if entries is not None:
                self._apply(entries)
                self._offline_samples = {
                    key: {**sample, "state": "offline"} for key, sample in self.samples.items()
                    if key not in names
                }
            # A LAN placeholder can indicate an offline helper, but must never
            # replace a confirmed peer, inherit its readings or authorize I/O.
            placeholders = self._resolve(unique_names, entries or {})
            for device in devices:
                device.pop("helper", None)
                device["history_available"] = False
                if device["id"] in placeholders:
                    device["helper"] = {"state": "offline", "series": uuid4().hex}
                    self._offline_samples[device["id"]] = device["helper"]
            return
        if entries is not None:
            self.discovery_available = True
        self._offline_samples = {}
        self.names = unique_names
        # A complete inventory is authoritative even if config is unreadable.
        # Never transfer readings between devices sharing a lowercase card ID.
        identities = {}
        for device in devices:
            key = device["id"]
            if key not in unique_names or not device.get("history_available", True):
                device["history_available"] = False
                continue
            role = "host" if device.get("is_self") else "lan" if device.get("status") == "not_joined" else "peer"
            identities[key] = (role, device.get("_stable_id", key))
        for key in self._identities.keys() | self.targets.keys():
            if key not in unique_names or self._identities.get(key) != identities.get(key):
                self._forget(key)
                self.targets.pop(key, None)
                self._history_ids.pop(key, None)
        self._identities = identities
        self._apply(entries)
        for device in devices:
            key = device["id"]
            if key in identities:
                if key not in self._history_ids:
                    self._history_ids[key] = uuid4().hex
                device["history_identity"] = self._history_ids[key]
            if not self.suspended and key in self.targets:
                device["helper"] = self.snapshot(key)
            else:
                device.pop("helper", None)

    def _config(self) -> dict[str, Pair | None]:
        def helpers(path: Path) -> dict[str, Any]:
            data = read_devices(path)
            if not isinstance(data.get("helpers", {}), dict):
                raise OSError("Cannot read helper configuration")
            return data.get("helpers", {})

        path = devices_path()
        if self.public_roots:
            try:
                if not stat.S_ISREG(path.stat().st_mode):
                    raise OSError("Invalid helper configuration file")
            except (FileNotFoundError, NotADirectoryError):
                return {}
        config = helpers(path)
        if not config:
            return {}
        roots = [root.resolve() for root in self.public_roots]
        resolved = path.resolve()
        if any(resolved.is_relative_to(root) for root in roots):
            return {}
        # A slow root check may have outlived the preliminary pairing.
        if roots:
            config = helpers(resolved)
        # Card lookup is case-insensitive. Keep the original opaque ID for
        # authorization and never pick between colliding configuration keys.
        entries: dict[str, Pair | None] = {}
        for name, value in config.items():
            key = name.lower().rstrip(".")
            entries[key] = None if key in entries else pairing(value, name)
        return entries

    async def _refresh(self) -> Generation | None:
        async with self._config_lock:
            if not self.discovery_available:
                return None
            attachment = self._attachment
            try:
                entries, generation = await self._read()
            except TimeoutError:
                entries, generation = {}, None
            # A newer attachment can time out waiting for this lock. A read
            # that predates that timeout cannot lift the suspension.
            if attachment != self._attachment:
                return None
            self._apply(entries if generation is not None else None)
            return generation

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
            async with asyncio.timeout(AUTH_TIMEOUT):
                ownership = await asyncio.to_thread(_current_addresses)
                if generation != await asyncio.to_thread(_generation):
                    return None, None, None
        except (TimeoutError, OSError, RuntimeError):
            return None, None, None
        return generation, initial, ownership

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
            self._pair_generations.clear()
            self.next_poll = 0
            return

        targets = self._resolve(self.names, entries)
        if not self.suspended and targets == self.targets:
            return
        self.suspended = not self.discovery_available
        for key, pair in self.targets.items():
            if key not in targets or targets[key] != pair:
                self._forget(key)
        # Re-adding the same URL and credentials still starts a new pairing.
        for key in targets:
            if key not in self.samples:
                self.samples[key] = {"state": "pending", "series": uuid4().hex}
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
            ("Authorization", f"Bearer {pair.token}"), ("X-NodeHQ-Network", "1"),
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
        if await self._refresh() is None or not self.targets or time.monotonic() < self.next_poll:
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
                            "series": uuid4().hex if clock_rollback else previous["series"],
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
        if not self.discovery_available:
            return self._offline_samples
        # The app owns one refresh. A slow fleet or disconnected browser
        # must not cancel queued work, start a duplicate batch or hold a lock.
        if self._batch is None or self._batch.done():
            self._batch = asyncio.create_task(self._poll_once())
        batch = self._batch
        done, _ = await asyncio.wait({batch}, timeout=POLL_DEADLINE)
        if done:
            batch.result()
        if self.suspended:
            return self._offline_samples
        return {key: self.snapshot(key) for key in self.targets}

    async def close(self) -> None:
        if self._batch and not self._batch.done():
            self._batch.cancel()
            await asyncio.gather(self._batch, return_exceptions=True)
        if self._reading and not self._reading.done():
            self._reading.cancel()
            await asyncio.gather(self._reading, return_exceptions=True)
