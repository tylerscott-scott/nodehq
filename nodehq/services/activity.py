"""A private, bounded activity feed. Only known events can supply display text."""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager, suppress
from itertools import islice
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from nodehq.config import Settings
from nodehq.services.metrics_history import valid_id

LIMIT = 500
MESSAGES = {
    "device.offline": "Went offline",
    "device.online": "Back online",
    "alert.offline": "Device offline",
    "alert.online": "Device back online",
    "alert.disk": "Disk nearly full",
    "alert.stalled": "Render stalled",
    "alert.test": "NodeHQ test alert",
    "alert.ack": "Alert acknowledged",
    "job.started": "Render started",
    "job.resumed": "Render resumed",
    "job.complete": "Render complete",
    "job.speedtest": "Throughput test finished",
    "job.failed": "Throughput test failed",
    "wake.sent": "Wake packet sent",
    "transfer.started": "Transfer started",
    "transfer.complete": "Transfer complete",
    "transfer.canceled": "Transfer canceled",
    "terminal.stop": "Terminal session stopped",
    "terminal.create": "Terminal session created",
    "terminal.attach": "Terminal connected",
    "terminal.input": "Terminal input sent",
    "terminal.key": "Terminal key sent",
    "terminal.failed": "Terminal action failed",
    "audit.snapshot": "Screen captured",
    "audit.input": "Screen input sent",
    "audit.failed": "Screen action unavailable or denied",
    "audit.clipboard": "Clipboard updated",
}
Event = dict[str, Any]


class Activity:
    def __init__(self, path: Path | None = None):
        self.path = path
        self._events: deque[Event] = deque(maxlen=LIMIT)
        self._lock = threading.RLock()
        self._last_input: float | None = None
        self._batch = False
        self._checkpoint: dict[str, Any] = {}
        if path is not None:
            self._restore(path)

    @classmethod
    def live(cls, cfg: Settings) -> Activity:
        if cfg.demo_mode or str(cfg.fleet_db_path) == ":memory:":
            return cls()
        path = cfg.fleet_db_path.parent / "state" / "activity.jsonl"
        if (path.is_symlink() or path.parent.is_symlink() or path.resolve().is_relative_to(cfg.file_browser_root.resolve())
                or path.resolve() in {p.resolve() for p in (cfg.audit_log, cfg.fleet_db_path) if p}):
            raise ValueError("Activity requires a private path outside the file share")
        return cls(path)

    @classmethod
    def demo(cls) -> Activity:
        log = cls()
        now = time.time()
        log.add("terminal.attach", "workstation", now=now - 840)
        log.add("transfer.complete", "workstation", now=now - 540)
        log.add("job.started", "workstation", now=now - 360)
        log.add("device.online", "mini-pc", now=now - 180)
        log.add("alert.online", "mini-pc", now=now - 180)
        return log

    def _restore(self, path: Path) -> None:
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Activity requires a single-link regular file")
                if hasattr(os, "fchmod"):
                    os.fchmod(fd, 0o600)
                # A private checkpoint precedes the bounded event tail. Older files
                # contain events only. Never expose checkpoint data through recent().
                header = stream.readline(1024 * 1024)
                if header.startswith(b'{"monitor":') and header.endswith(b"\n"):
                    try:
                        self._restore_checkpoint(json.loads(header)["monitor"])
                    except (ValueError, TypeError, KeyError, RecursionError):
                        pass
                stream.seek(max(0, info.st_size - LIMIT * 512))
                for line in stream:
                    try:
                        row = json.loads(line)
                        code = row["code"]
                        device = row["device_id"]
                        if (code not in MESSAGES or not re.fullmatch("[0-9a-f]{32}", row["id"])
                                or not valid_id(device)
                                or not 0 <= row["time"] < 1e12
                                or type(row["time"]) not in (int, float)
                                or not re.fullmatch("[0-9a-f]{32}|", row["alert_id"])):
                            continue
                        self._events.append({k: row[k] for k in ("code", "id", "time", "device_id", "alert_id")})
                    except (ValueError, TypeError, KeyError, RecursionError):
                        continue
        except FileNotFoundError:
            pass
        except OSError:
            # Don't overwrite a file we couldn't safely inspect.
            self.path = None
            logging.getLogger(__name__).warning("Activity history unavailable. Using memory.")

    def _restore_checkpoint(self, state: dict[str, Any]) -> None:
        full, cooldowns = state["full"], state["cooldowns"]
        if not isinstance(full, list) or not all(valid_id(device) for device in full):
            return
        watermarks = {"active": state.get("active"), "stalled": state["stalled"], "completed": state.get("completed")}
        render_id = state.get("render_id")
        if render_id is not None and not re.fullmatch("[0-9a-f]{64}", render_id):
            return
        if watermarks["active"] is not None and render_id is None:
            return
        if sum(value is not None for value in watermarks.values()) > 1:
            return
        for key, watermark in watermarks.items():
            if watermark is None:
                continue
            if not isinstance(watermark, list):
                return
            done, last = watermark
            if type(done) is not int or done <= 0 or type(last) not in (int, float) or not 0 <= last < 1e12:
                return
            watermarks[key] = (done, last)
        restored = []
        for code, device, when in cooldowns:
            if (code not in ("alert.disk", "alert.stalled", "alert.online", "alert.offline")
                    or not valid_id(device) or type(when) not in (int, float) or not 0 <= when < 1e12):
                return
            restored.append((code, device, when))
        self._checkpoint = {"full": full, **watermarks, "render_id": render_id, "cooldowns": restored}

    @property
    def checkpoint(self) -> dict[str, Any]:
        return self._checkpoint

    @contextmanager
    def observation(self) -> Iterator[dict[str, Any]]:
        """Commit events and their detector state together, including silent recoveries."""
        with self._lock:
            latest = self._events[-1] if self._events else None
            state = self._checkpoint.copy()
            self._batch = True
            try:
                yield state
            finally:
                self._batch = False
                if state != self._checkpoint or (self._events and self._events[-1] is not latest):
                    self._checkpoint = state
                    self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        tmp = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.path.parent.is_symlink():
                raise OSError
            with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False, encoding="utf-8") as stream:
                tmp = Path(stream.name)
                if self._checkpoint:
                    stream.write(json.dumps({"monitor": self._checkpoint}, separators=(",", ":")) + "\n")
                for event in self._events:
                    stream.write(json.dumps(event, separators=(",", ":")) + "\n")
            os.replace(tmp, self.path)
        except OSError:
            logging.getLogger(__name__).warning("Could not persist activity history")
        finally:
            if tmp:
                with suppress(OSError):
                    tmp.unlink(missing_ok=True)

    def add(self, code: str, device_id: str = "host", *, now: float | None = None, alert_id: str = "") -> Event:
        if code not in MESSAGES or not valid_id(device_id):
            raise ValueError("Invalid activity")
        event = {"id": uuid4().hex, "time": time.time() if now is None else now,
                 "code": code, "device_id": device_id, "alert_id": alert_id}
        with self._lock:
            self._events.append(event)
            if not self._batch:
                self._save()
        return self._public(event)

    def add_terminal(self, code: str) -> None:
        with self._lock:
            if code == "terminal.input":
                now = time.monotonic()
                if self._last_input is not None and now - self._last_input < 30:
                    return
                self._last_input = now
            self.add(code)

    @staticmethod
    def _public(event: Event) -> Event:
        return {**event, "kind": event["code"].split(".")[0], "message": MESSAGES[event["code"]]}

    def recent(self, limit: int = LIMIT, kind: str | None = None, device_id: str | None = None) -> list[Event]:
        with self._lock:
            matches = (self._public(e) for e in reversed(self._events)
                       if (kind is None or e["code"].startswith(kind + "."))
                       and (device_id is None or e["device_id"] == device_id))
            return list(islice(matches, limit))

    def alerts(self) -> list[Event]:
        events = self.recent(kind="alert")
        acked = {e["alert_id"] for e in events if e["code"] == "alert.ack"}
        return [{**e, "acked": e["id"] in acked} for e in events if e["code"] != "alert.ack"]

    def acknowledge(self, alert_id: str) -> Event | None:
        with self._lock:
            for alert in self.alerts():
                if alert["id"] == alert_id:
                    if not alert["acked"]:
                        self.add("alert.ack", alert["device_id"], alert_id=alert_id)
                    return {**alert, "acked": True}
        return None


class ActivityHandler(logging.Handler):
    """Project audit outcomes without retaining actors, peers, clip IDs or payloads."""

    def __init__(self, activity: Activity):
        super().__init__()
        self.activity = activity
        self.last: dict[str, float] = {}

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = json.loads(record.getMessage())
            group, _, action = entry["event"].partition(".")
            result = entry.get("result")
            if group == "tmux":
                code = "terminal." + action if result == "ok" else "terminal.failed"
            elif group == "screen":
                code = "audit." + action if result in {"posted", "captured"} else "audit.failed"
            elif group == "clipboard":
                code = "audit.clipboard"
            else:
                return
            # Coalesce bursts of pointer, capture and terminal input in this view only.
            now = time.monotonic()
            if group == "screen" or action in {"input", "key"}:
                if now - self.last.get(code, -30) < 30:
                    return
                self.last[code] = now
            self.activity.add(code)
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            return
