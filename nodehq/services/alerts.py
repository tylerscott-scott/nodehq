"""Local detection and explicit, best-effort phone delivery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Iterator
from urllib.parse import urlsplit

import httpx

from nodehq.config import Settings, numeric_env
from nodehq.services.activity import Activity, Event, LIMIT
from nodehq.services.metrics_history import valid_id
from nodehq.devices import DeviceSnapshot
from nodehq.services.fleet import get_fleet_status
from nodehq.services.v2_services import UnknownDeviceError, inspect_render_progress, validate_device_id

POLL_SECONDS = 30
DEVICE_TTL = 3600
DELIVERY_LIMIT = 64
DELIVERY_SECONDS = 8
logger = logging.getLogger(__name__)


def _endpoint(name: str) -> str:
    url = os.getenv(name, "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.port == 0 or parts.netloc.endswith(":") or "#" in url or "\\" in url
                or not re.fullmatch(r"[!-~]+", url)
                or not re.fullmatch(r"[a-zA-Z0-9_.:-]+", parts.hostname)):
            raise ValueError
    except ValueError:
        raise ValueError(f"Invalid {name}. Expected an HTTP or HTTPS URL without credentials or fragments.") from None
    return url


@dataclass(frozen=True)
class AlertConfig:
    ntfy: str = field(default="", repr=False)
    token: str = field(default="", repr=False)
    webhook: str = field(default="", repr=False)
    grace_seconds: int = 60
    cooldown_seconds: int = 300
    disk_percent: int = 90
    stall_seconds: int = 900

    @classmethod
    def from_env(cls) -> AlertConfig:
        token = os.getenv("NODEHQ_ALERT_NTFY_TOKEN", "").strip()
        if token and not re.fullmatch(r"[!-~]+", token):
            raise ValueError("Invalid NODEHQ_ALERT_NTFY_TOKEN")
        return cls(
            ntfy=_endpoint("NODEHQ_ALERT_NTFY_URL"), token=token,
            webhook=_endpoint("NODEHQ_ALERT_WEBHOOK_URL"),
            grace_seconds=numeric_env("NODEHQ_ALERT_GRACE_SECONDS", 60, 0),
            cooldown_seconds=numeric_env("NODEHQ_ALERT_COOLDOWN_SECONDS", 300, 0),
            disk_percent=numeric_env("NODEHQ_ALERT_DISK_PERCENT", 90, 1, 100),
            stall_seconds=numeric_env("NODEHQ_ALERT_STALL_SECONDS", 900, 1),
        )

    def summary(self) -> dict[str, int | bool]:
        return {"ntfy": bool(self.ntfy), "webhook": bool(self.webhook),
                "grace_seconds": self.grace_seconds, "cooldown_seconds": self.cooldown_seconds,
                "disk_percent": self.disk_percent, "stall_seconds": self.stall_seconds}


async def _post(transport: httpx.AsyncHTTPTransport, url: str, body: bytes, headers: dict[str, str]) -> bool:
    # Use the transport directly. No redirects, cookies, proxy inheritance or
    # client request logging (even the path can be a secret).
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    target = httpx.URL(url, port=port)
    request = httpx.Request("POST", target, content=body, headers=headers)
    response = await transport.handle_async_request(request)
    try:
        return 200 <= response.status_code < 300
    finally:
        await response.aclose()


def _payload(channel: str, cfg: AlertConfig, alert: Event) -> tuple[bytes, dict[str, str]]:
    # Use only fixed copy on lock screens and third-party receivers.
    message = alert["message"] + ". Open NodeHQ for details."
    if channel == "ntfy":
        headers = {"Title": "NodeHQ", "Content-Type": "text/plain; charset=utf-8"}
        if cfg.token:
            headers["Authorization"] = "Bearer " + cfg.token
        return message.encode(), headers
    body = json.dumps({"text": message, "content": message, "event": alert["code"]}).encode()
    return body, {"Content-Type": "application/json"}


Delivery = tuple[float, Event, asyncio.Future[bool]]


class Deliveries:
    """One bounded FIFO per receiver. A slow receiver cannot stall the other or sampling."""

    def __init__(self, config: AlertConfig):
        self.config = config
        self.queues: dict[str, asyncio.Queue[Delivery]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        workers = []
        try:
            for channel in ("ntfy", "webhook"):
                if getattr(self.config, channel):
                    queue: asyncio.Queue[Delivery] = asyncio.Queue(DELIVERY_LIMIT)
                    self.queues[channel] = queue
                    workers.append(asyncio.create_task(self._worker(channel, queue)))
            if workers:
                self._loop = asyncio.get_running_loop()
            yield
        finally:
            self._loop = None
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            for queue in self.queues.values():
                while not queue.empty():
                    _, _, result = queue.get_nowait()
                    if not result.done():
                        result.set_result(False)
                    queue.task_done()
            self.queues.clear()

    def submit(self, events: list[Event]) -> None:
        """Register in producer order. Only the owning loop touches queues and futures."""
        loop = self._loop
        if loop is not None:
            for event in events:
                loop.call_soon_threadsafe(self.enqueue, event)

    def enqueue(self, event: Event) -> dict[str, asyncio.Future[bool]]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DELIVERY_SECONDS
        results = {}
        for channel, queue in self.queues.items():
            result = results[channel] = loop.create_future()
            try:
                queue.put_nowait((deadline, event, result))
            except asyncio.QueueFull:
                result.set_result(False)
                logger.warning("Alert queue full for %s", channel)
        return results

    async def _worker(self, channel: str, queue: asyncio.Queue[Delivery]) -> None:
        url = getattr(self.config, channel)
        async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
            while True:
                deadline, event, result = await queue.get()
                ok = False
                try:
                    if asyncio.get_running_loop().time() < deadline:
                        async with asyncio.timeout_at(deadline):
                            ok = await _post(transport, url, *_payload(channel, self.config, event))
                except Exception:
                    # Never log exception text, which may include the private URL.
                    pass
                finally:
                    if not result.done():
                        result.set_result(ok)
                    queue.task_done()
                if not ok:
                    logger.warning("Alert delivery failed for %s", channel)


class Alerts:
    def __init__(self, activity: Activity, config: AlertConfig):
        self.activity = activity
        self.config = config
        self.deliveries = Deliveries(config)
        self._collection_lock = threading.Lock()
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._links: dict[str, str] = {}
        self._online: dict[str, bool] = {}
        self._pending: dict[str, float] = {}
        self._reported: dict[str, bool] = {}
        state = activity.checkpoint
        self._full = set(state.get("full", ()))
        self._render_id: str | None = state.get("render_id")
        self._completed = state.get("completed") is not None
        self._stalled = state.get("stalled") is not None
        self._render: tuple[int, float] | None = state.get("active") or state.get("stalled") or state.get("completed")
        if state:
            self._last = {(code, device): when for code, device, when in state["cooldowns"]}
        else:
            # Legacy event-only history.
            self._last = {(a["code"], a["device_id"]): a["time"] for a in reversed(activity.alerts())
                          if a["code"] != "alert.test"}

    @contextmanager
    def _observation(self, now: float) -> Iterator[None]:
        with self._lock, self.activity.observation() as state:
            self._last = {key: t for key, t in self._last.items() if now - t < self.config.cooldown_seconds}
            try:
                yield
            finally:
                if state or self._full or self._render is not None or self._last:
                    state.update(full=sorted(self._full), render_id=self._render_id,
                                 active=self._render if not (self._stalled or self._completed) else None,
                                 stalled=self._render if self._stalled else None,
                                 completed=self._render if self._completed else None,
                                 cooldowns=[(*key, t) for key, t in self._last.items()])

    def _expire_devices(self, now: float) -> None:
        # Give restored disk conditions a full observation window after startup.
        for device in self._full - {"host"}:
            self._seen.setdefault(device, now)
        for device, seen in list(self._seen.items()):
            if now - seen < DEVICE_TTL:
                continue
            del self._seen[device]
            self._online.pop(device, None)
            self._reported.pop(device, None)
            self._pending.pop(device, None)
            if device != "host":
                self._full.discard(device)
        self._links = {alias: device for alias, device in self._links.items() if device in self._seen}

    @staticmethod
    def _wake_key(device: str) -> str:
        # A wake can precede the first fleet read. Keep non-history aliases
        # linkable without persisting their original text.
        if "." not in device and valid_id(device):
            return device
        return "wol-" + hashlib.sha256(device.encode()).hexdigest()

    def wake_id(self, device: str) -> str:
        key = self._wake_key(device)
        with self._lock:
            return self._links.get(key, key)

    def timeline(self, limit: int, kind: str | None, device_id: str | None) -> list[Event]:
        # A wake may predate the first linked fleet sample. Resolve its original
        # LAN ID before applying filters and limits, without rewriting history.
        with self._lock:
            links = self._links.copy()
        # A dotted fleet ID is public to this timeline, but an unlinked
        # Wake alias still uses its private key until discovery identifies it.
        selected = device_id
        if device_id:
            key = self._wake_key(device_id)
            selected = links.get(key, device_id)
            if key != device_id and key not in links:
                links[key] = device_id
        if not links:
            return self.activity.recent(limit, kind, selected)
        events = self.activity.recent(LIMIT, kind)
        for event in events:
            if event["code"] == "wake.sent":
                event["device_id"] = links.get(event["device_id"], event["device_id"])
        return [e for e in events if selected is None or selected == e["device_id"]][:limit]

    def summary(self) -> dict[str, Any]:
        alerts = self.activity.alerts()
        count = sum(not a["acked"] for a in alerts)
        return {"alerts": alerts, "unread_count": count, "active_count": count, "config": self.config.summary()}

    async def send_test(self) -> dict[str, Any]:
        alert = await asyncio.to_thread(self.activity.add, "alert.test")
        results = self.deliveries.enqueue(alert)
        if results:
            await asyncio.wait(results.values(), timeout=DELIVERY_SECONDS)
        delivery = {key: result.done() and result.result() for key, result in results.items()}
        return {"alert": alert, "delivery": delivery}

    def _trigger(self, code: str, device: str, now: float, out: list[Event]) -> bool:
        last = self._last.get((code, device))
        if last is not None and now - last < self.config.cooldown_seconds:
            return False
        self._last[code, device] = now
        out.append(self.activity.add(code, device, now=now))
        return True

    def _disk(self, device: str, percent: Any, now: float, out: list[Event]) -> None:
        if type(percent) not in (int, float) or not 0 <= percent <= 100:
            return
        if percent < self.config.disk_percent:
            self._full.discard(device)
        elif device not in self._full and self._trigger("alert.disk", device, now, out):
            self._full.add(device)

    def observe_fleet(self, snapshot: dict[str, Any], *, now: float | None = None) -> list[Event]:
        if snapshot.get("mode") == "demo":
            return []
        now = time.time() if now is None else now
        out: list[Event] = []
        with self._observation(now):
            self._expire_devices(now)
            observed = set()
            for row in snapshot.get("devices") or ():
                if not isinstance(row, dict):
                    continue
                device = row.get("id")
                if not valid_id(device):
                    continue
                self._seen[device] = now
                # The fleet adapter supplies wol_id only for allowlisted devices.
                wol = row.get("wol_id")
                if isinstance(wol, str) and wol and wol != device:
                    self._links[self._wake_key(wol)] = device
                lan = row.get("lan_id")
                if isinstance(lan, str) and lan != device:
                    with suppress(UnknownDeviceError):
                        validate_device_id(lan)
                        self._links[self._wake_key(lan)] = device
                self._disk(device, row.get("disk_percent"), now, out)
                if row.get("status") not in ("online", "offline"):
                    continue
                observed.add(device)
                online = row["status"] == "online"
                state = "online" if online else "offline"
                if device not in self._online:
                    self._online[device] = self._reported[device] = online
                if self._online[device] == online:
                    self._pending.pop(device, None)
                else:
                    if not online and now - self._pending.setdefault(device, now) < self.config.grace_seconds:
                        continue
                    self._pending.pop(device, None)
                    self._online[device] = online
                    self.activity.add("device." + state, device, now=now)
                # If a device keeps flapping, send only its settled state after cooldown.
                if self._reported[device] != online and self._trigger("alert." + state, device, now, out):
                    self._reported[device] = online
            # Missing peers and unavailable snapshots are not offline evidence.
            for device in self._pending.keys() - observed:
                del self._pending[device]
        return out

    def observe_render(self, progress: dict[str, Any], *, directory: Path | None = None,
                       now: float | None = None) -> list[Event]:
        now = time.time() if now is None else now
        out: list[Event] = []
        done, total = progress["frames_done"], progress["frames_total"]
        last = progress.get("last_frame_mtime")
        root = str(directory.resolve()) if directory else ""
        render_id = hashlib.sha256(json.dumps([root, total]).encode()).hexdigest()
        with self._observation(now):
            if self._render_id != render_id:
                self._render_id = render_id
                self._render = None
                self._completed = self._stalled = False
                self._last.pop(("alert.stalled", "host"), None)
            if not done or last is None:
                return out
            if done >= total:
                if self._render and not self._completed:
                    self.activity.add("job.complete", now=now)
                self._render = (done, max(last, self._render[1]) if self._render else last)
                self._completed = True
                self._stalled = False
                return out
            if self._completed and self._render:
                if last <= self._render[1]:
                    return out
                self._completed = False
                self._render = None
            # Deleting frames can lower both counters. Keep the last real
            # progress watermark until a new frame or a newer write appears.
            if self._render is None or done > self._render[0] or last > self._render[1]:
                if self._render is None:
                    self.activity.add("job.started", now=now)
                elif self._stalled:
                    self.activity.add("job.resumed", now=now)
                self._render = (done, last)
                self._stalled = False
            if not self._stalled and now - self._render[1] >= self.config.stall_seconds:
                self._stalled = self._trigger("alert.stalled", "host", now, out)
        return out

    def collect_fleet(self, settings: Settings) -> tuple[dict[str, Any], DeviceSnapshot | None, list[Event]]:
        # Serialize the read itself, not just mutation of detector state.
        with self._collection_lock:
            try:
                snapshot, inventory = get_fleet_status(wol_allowlist=settings.wol_allowlist)
                events = self.observe_fleet(snapshot)
            except Exception:
                self.observe_fleet({"devices": []})
                raise
            # Both browser and monitor reads hand off here, before the next
            # snapshot can observe a recovery or a slow render scan can start.
            self.deliveries.submit(events)
            return snapshot, inventory, events

    def sample(self, settings: Settings) -> list[Event]:
        out: list[Event] = []
        if settings.demo_mode or settings.hosted_demo:
            return out
        try:
            disk = shutil.disk_usage(settings.fleet_db_path.parent)
            if disk.total:
                now = time.time()
                with self._observation(now):
                    self._disk("host", 100 * (disk.total - disk.free) / disk.total, now, out)
                self.deliveries.submit(out)
        except OSError:
            pass
        try:
            _, _, events = self.collect_fleet(settings)
            out.extend(events)
        except Exception:
            logger.warning("Fleet sample unavailable")
        if settings.blender_render_dir:
            try:
                progress = inspect_render_progress(str(settings.blender_render_dir), settings.blender_total_frames)
                events = self.observe_render(progress, directory=settings.blender_render_dir)
                self.deliveries.submit(events)
                out.extend(events)
            except (OSError, ValueError, TypeError, KeyError):
                logger.warning("Render sample unavailable")
        return out

    async def monitor(self, settings: Settings) -> None:
        while not (settings.demo_mode or settings.hosted_demo):
            await asyncio.sleep(POLL_SECONDS)
            try:
                await asyncio.to_thread(self.sample, settings)
            except Exception:
                # A broken adapter must not terminate monitoring or expose its details.
                logger.warning("Alert sampling interrupted")
