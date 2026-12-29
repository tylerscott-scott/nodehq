"""Local detection and explicit, best-effort phone delivery."""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from nodehq.config import Settings, numeric_env
from nodehq.services.activity import Activity, DEVICE_ID, Event
from nodehq.services.fleet import get_fleet_status
from nodehq.services.v2_services import inspect_render_progress

POLL_SECONDS = 30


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


def _post(url: str, body: bytes, headers: dict[str, str]) -> bool:
    # No redirects, proxy inheritance or request logging (even the path can be a secret).
    parts = urlsplit(url)
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = connection(parts.hostname, parts.port, timeout=4)
    try:
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        conn.request("POST", target, body=body, headers=headers)
        with conn.getresponse() as response:
            return 200 <= response.status < 300
    finally:
        conn.close()


def deliver(cfg: AlertConfig, alert: Event) -> dict[str, bool]:
    # Use only fixed copy on lock screens and third-party receivers.
    message = alert["message"] + ". Open NodeHQ for details."
    result = {}
    for channel, url in (("ntfy", cfg.ntfy), ("webhook", cfg.webhook)):
        if not url:
            continue
        if channel == "ntfy":
            headers = {"Title": "NodeHQ", "Content-Type": "text/plain; charset=utf-8"}
            if cfg.token:
                headers["Authorization"] = "Bearer " + cfg.token
            body = message.encode()
        else:
            headers = {"Content-Type": "application/json"}
            body = json.dumps({"text": message, "content": message, "event": alert["code"]}).encode()
        try:
            result[channel] = _post(url, body, headers)
        except (OSError, http.client.HTTPException, ValueError, OverflowError):
            result[channel] = False
        if not result[channel]:
            logging.getLogger(__name__).warning("Alert delivery failed for %s", channel)
    return result


class Alerts:
    def __init__(self, activity: Activity, config: AlertConfig):
        self.activity = activity
        self.config = config
        self._lock = threading.Lock()
        self._online: dict[str, bool] = {}
        self._pending: dict[str, float] = {}
        self._reported: dict[str, bool] = {}
        self._full: set[str] = set()
        self._last = {(a["code"], a["device_id"]): a["time"] for a in reversed(activity.alerts())}
        self._render: tuple[int, float] | None = None
        self._stalled = False

    def summary(self) -> dict[str, Any]:
        alerts = self.activity.alerts()
        count = sum(not a["acked"] for a in alerts)
        return {"alerts": alerts, "unread_count": count, "active_count": count, "config": self.config.summary()}

    def send_test(self) -> dict[str, Any]:
        alert = self.activity.add("alert.test")
        return {"alert": alert, "delivery": deliver(self.config, alert)}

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
        with self._lock:
            observed = set()
            for row in snapshot.get("devices") or ():
                if not isinstance(row, dict):
                    continue
                device = row.get("id")
                if not isinstance(device, str) or not DEVICE_ID.fullmatch(device):
                    continue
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

    def observe_render(self, progress: dict[str, Any], *, now: float | None = None) -> list[Event]:
        now = time.time() if now is None else now
        out: list[Event] = []
        done, total = progress["frames_done"], progress["frames_total"]
        last = progress.get("last_frame_mtime")
        with self._lock:
            if not done or done >= total or last is None:
                if self._render and done >= total:
                    self.activity.add("job.complete", now=now)
                self._render = None
                self._stalled = False
                return out
            if self._render != (done, last):
                if self._render is None:
                    self.activity.add("job.started", now=now)
                elif self._stalled:
                    self.activity.add("job.resumed", now=now)
                self._render = (done, last)
                self._stalled = False
            if not self._stalled and now - last >= self.config.stall_seconds:
                self._stalled = self._trigger("alert.stalled", "host", now, out)
        return out

    def sample(self, settings: Settings) -> None:
        if settings.demo_mode:
            return
        out: list[Event] = []
        try:
            disk = shutil.disk_usage(settings.fleet_db_path.parent)
            if disk.total:
                with self._lock:
                    self._disk("host", 100 * (disk.total - disk.free) / disk.total, time.time(), out)
        except OSError:
            pass
        try:
            snapshot = get_fleet_status(wol_allowlist=settings.wol_allowlist)
            out.extend(self.observe_fleet(snapshot))
        except (OSError, ValueError, TypeError, AttributeError):
            logging.getLogger(__name__).warning("Fleet sample unavailable")
        if settings.blender_render_dir:
            try:
                progress = inspect_render_progress(str(settings.blender_render_dir), settings.blender_total_frames)
                out.extend(self.observe_render(progress))
            except (OSError, ValueError, TypeError, KeyError):
                logging.getLogger(__name__).warning("Render sample unavailable")
        for event in out:
            deliver(self.config, event)

    async def monitor(self, settings: Settings) -> None:
        while not settings.demo_mode:
            await asyncio.sleep(POLL_SECONDS)
            try:
                await asyncio.to_thread(self.sample, settings)
            except Exception:
                # A broken adapter must not terminate monitoring or expose its details.
                logging.getLogger(__name__).warning("Alert sampling interrupted")
