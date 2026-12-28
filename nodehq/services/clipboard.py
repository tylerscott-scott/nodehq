"""Single-hub clipboard. Only the live instance has a backing file or audit sink."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, StrictBool, StrictStr

from nodehq.audit import record
from nodehq.services.v2_services import NodeHQError

MAX_CLIPBOARD_BYTES = 100 * 1024
HISTORY_LIMIT = 5
PINNED_LIMIT = 50
SENSITIVE_DEFAULT_TTL = 300
Kind = Literal["text", "url", "snippet"]
Timestamp = Annotated[float, Field(allow_inf_nan=False, strict=True)]


class ClipNotFound(Exception):
    pass


def infer_kind(body: str) -> Kind:
    value = body.strip()
    try:
        url = urlsplit(value)
        if url.scheme in {"http", "https"} and url.hostname and not any(c.isspace() for c in value):
            return "url"
    except ValueError:
        pass
    return "text"


def check_size(body: str) -> None:
    if len(body.encode("utf-8")) > MAX_CLIPBOARD_BYTES:
        raise NodeHQError(f"Clipboard payload exceeds {MAX_CLIPBOARD_BYTES} byte limit")


class Clip(BaseModel):
    id: StrictStr
    kind: Kind
    body: StrictStr
    source_device: StrictStr
    created_at: Timestamp
    updated_at: Timestamp
    ttl_expires_at: Timestamp | None
    sensitive: StrictBool
    pinned: StrictBool

    def entry(self, reveal: str | None = None) -> dict[str, Any]:
        masked = self.sensitive and self.id != reveal
        body = None if masked else self.body
        return {
            **dict(self), "body": body, "text": body, "bytes": len(self.body.encode("utf-8")),
            "preview": "••••••••" if masked else self.body[:120],
        }


class Clipboard:
    def __init__(self, path: Path | None = None, audit: logging.Logger | None = None) -> None:
        self._path = path
        self._audit = audit
        self._lock = threading.Lock()
        self._items = self._load()

    def _load(self) -> list[Clip]:
        if self._path is None:
            return []
        try:
            rows = json.loads(self._path.read_text(encoding="utf-8"))
            items = [Clip(**row) for row in rows]
            if len({c.id for c in items}) != len(items):
                self._quarantine()
                return []
            for item in items:
                if str(UUID(item.id, version=4)) != item.id:
                    self._quarantine()
                    return []
                if item.ttl_expires_at is not None and (item.pinned or item.ttl_expires_at <= item.created_at):
                    self._quarantine()
                    return []
                check_size(item.body)
            return items
        except FileNotFoundError:
            return []
        except (ValueError, TypeError, NodeHQError):
            self._quarantine()
            return []

    def _quarantine(self) -> None:
        if self._path is None or not self._path.exists():
            return
        target = self._path.with_name(self._path.name + ".corrupt")
        if target.exists():
            index = 1
            while True:
                candidate = self._path.with_name(f"{self._path.name}.corrupt.{index}")
                if not candidate.exists():
                    target = candidate
                    break
                index += 1
        try:
            os.replace(self._path, target)
        except OSError:
            logging.getLogger(__name__).warning("Clipboard state was unreadable and could not be moved aside")
            return
        logging.getLogger(__name__).warning("Clipboard state was unreadable; moved to %s", target.name)

    def _save(self, items: list[Clip]) -> None:
        # Publish in memory only after the atomic replacement succeeds.
        if self._path is not None:
            tmp = None
            try:
                self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile("w", dir=self._path.parent, encoding="utf-8",
                                                 delete=False) as out:
                    tmp = Path(out.name)
                    json.dump([dict(c, preview=c.body[:120]) for c in items], out, ensure_ascii=False)
                os.replace(tmp, self._path)
            finally:
                if tmp is not None:
                    tmp.unlink(missing_ok=True)
        self._items = items

    def _record(self, event: str, item: Clip, actor: str | None = None) -> None:
        if self._audit:
            record(self._audit, f"clipboard.{event}", item.id, actor=actor)

    def _expire(self, now: float) -> None:
        expired = [c for c in self._items if not c.pinned and c.ttl_expires_at is not None
                   and c.ttl_expires_at <= now]
        if expired:
            self._save([c for c in self._items if c not in expired])
            for item in expired:
                self._record("expire", item)

    def sweep(self) -> None:
        with self._lock:
            self._expire(time.time())

    def listing(self, reveal: str | None) -> dict[str, Any]:
        with self._lock:
            self._expire(time.time())
            history = [c.entry(reveal) for c in self._items]
            return {"latest": history[0] if history else None, "history": history,
                    "max_bytes": MAX_CLIPBOARD_BYTES, "server_time": time.time()}

    def _prepend(self, item: Clip, others: list[Clip]) -> None:
        items = [item, *others]
        recent = [c.id for c in items if not c.pinned][:HISTORY_LIMIT]
        self._save([c for c in items if c.pinned or c.id in recent])

    def push(self, body: str, source_device: str, kind: Kind | None,
             ttl_seconds: float | None, sensitive: bool, actor: str | None = None) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            self._expire(now)
            check_size(body)
            if sensitive and ttl_seconds is None:
                ttl_seconds = SENSITIVE_DEFAULT_TTL
            item = Clip(id=str(uuid4()), body=body, kind=kind or infer_kind(body),
                        source_device=source_device.strip()[:48] or "Browser",
                        pinned=False, sensitive=sensitive, created_at=now, updated_at=now,
                        ttl_expires_at=now + ttl_seconds if ttl_seconds is not None else None)
            self._prepend(item, self._items)
            self._record("push", item, actor)
            return item.entry(item.id)

    def change(self, clip_id: str, action: Literal["pin", "unpin", "edit", "delete"],
               body: str | None = None, kind: Kind | None = None,
               actor: str | None = None) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            self._expire(now)
            item = next((c for c in self._items if c.id == clip_id), None)
            if item is None:
                raise ClipNotFound
            others = [c for c in self._items if c.id != clip_id]
            if action == "delete":
                self._save(others)
                self._record(action, item, actor)
                return {"id": clip_id, "deleted": True}
            if action == "edit":
                if not item.pinned or body is None:
                    raise NodeHQError("Only pinned clips can be edited")
                check_size(body)
                updated = Clip(**dict(item, body=body, kind=kind or item.kind, updated_at=now))
            else:
                pinned = action == "pin"
                if item.pinned == pinned:
                    return item.entry()
                if pinned and sum(1 for c in self._items if c.pinned) >= PINNED_LIMIT:
                    raise NodeHQError(f"Pinned clipboard limit is {PINNED_LIMIT}")
                updated = Clip(**dict(item, pinned=pinned, ttl_expires_at=None, updated_at=now))
            # An older pin must survive returning to a full five-item history.
            if action == "unpin":
                self._prepend(updated, others)
            else:
                self._save([updated if c.id == clip_id else c for c in self._items])
            self._record(action, updated, actor)
            return updated.entry()
