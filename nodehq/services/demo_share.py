"""Per-application sample files and bounded, volatile demo uploads."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePath
from typing import Any

from nodehq.security import PathTraversalError, is_denied_path_segment
from nodehq.services.files import MAX_PREVIEW_BYTES, preview_bytes
from nodehq.services.v2_services import MAX_CHUNK_SIZE, sanitize_filename

MAX_DEMO_BYTES = 16 * 1024 * 1024
MAX_DEMO_FILES = 64
MAX_DEMO_CHUNKS = 4096
UPLOAD_IDLE_SECONDS = 15 * 60


@dataclass
class _Upload:
    name: str
    size: int
    chunk_size: int
    chunks: dict[int, bytes] = field(default_factory=dict)
    updated: float = field(default_factory=time.monotonic)

    @property
    def count(self) -> int:
        return (self.size + self.chunk_size - 1) // self.chunk_size

    def limit(self, index: int) -> int:
        if not 0 <= index < self.count:
            raise ValueError("Invalid chunk index")
        return min(self.chunk_size, self.size - index * self.chunk_size)


class DemoShare:
    def __init__(self, samples: dict[str, str]) -> None:
        self._lock = threading.Lock()
        self._files = {name: (text.encode(), "2026-01-01T00:00:00+00:00") for name, text in samples.items()}
        self._pending: dict[str, _Upload] = {}

    def listing(self, path: str) -> dict[str, Any]:
        if path.strip():
            raise FileNotFoundError("Directory not found")
        with self._lock:
            entries = [
                {"name": name, "path": name, "size": len(data), "is_dir": False, "modified_at": modified}
                for name, (data, modified) in sorted(self._files.items())
            ]
        return {"root_name": "demo-share", "path": "", "breadcrumbs": [{"label": "NodeHQ", "path": ""}],
                "entries": entries, "truncated": False}

    def read(self, path: str) -> bytes:
        name = path.strip()
        if "/" in name or "\\" in name or "\x00" in name or is_denied_path_segment(name):
            raise PathTraversalError("Restricted demo path")
        with self._lock:
            if name not in self._files:
                raise FileNotFoundError("File not found")
            return self._files[name][0]

    def preview(self, path: str) -> dict[str, Any]:
        data = self.read(path)
        return preview_bytes(path.strip(), path.strip(), len(data), data[:MAX_PREVIEW_BYTES + 1])

    def _expire(self) -> None:
        cutoff = time.monotonic() - UPLOAD_IDLE_SECONDS
        for uid in [uid for uid, upload in self._pending.items() if upload.updated < cutoff]:
            del self._pending[uid]

    def _upload(self, uid: str) -> _Upload:
        self._expire()
        if uid not in self._pending:
            raise ValueError("Unknown demo upload")
        return self._pending[uid]

    def init_upload(self, filename: str, total_size: int, *, chunk_size: int) -> str:
        name = sanitize_filename(filename)
        if len(name.encode()) > 255 or not 0 <= total_size <= MAX_DEMO_BYTES:
            raise ValueError("Invalid demo filename or file size")
        if not 1 <= chunk_size <= MAX_CHUNK_SIZE:
            raise ValueError("Invalid chunk size")
        upload = _Upload(name, total_size, chunk_size)
        if upload.count > MAX_DEMO_CHUNKS:
            raise ValueError("Too many demo chunks")
        with self._lock:
            self._expire()
            # Reserve the whole file up front, including unfinished uploads.
            used = sum(len(data) for data, _ in self._files.values()) + sum(u.size for u in self._pending.values())
            if used + total_size > MAX_DEMO_BYTES or len(self._files) + len(self._pending) >= MAX_DEMO_FILES:
                raise ValueError("Demo share quota exceeded")
            uid = secrets.token_hex(16)
            self._pending[uid] = upload
            return uid

    def chunk_limit(self, upload_id: str, index: int) -> int:
        with self._lock:
            return self._upload(upload_id).limit(index)

    def put_chunk(self, upload_id: str, index: int, data: bytes | bytearray, sha256: str | None) -> dict[str, Any]:
        with self._lock:
            upload = self._upload(upload_id)
            if len(data) != upload.limit(index):
                raise ValueError("Incorrect chunk size")
            if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256.strip().lower():
                raise ValueError("Chunk digest mismatch")
            upload.chunks[index] = bytes(data)
            upload.updated = time.monotonic()
            return {"upload_id": upload_id, "index": index, "bytes": len(data)}

    def complete(self, upload_id: str, sha256: str) -> dict[str, Any]:
        with self._lock:
            upload = self._upload(upload_id)
            if len(upload.chunks) != upload.count:
                raise ValueError("Upload is missing chunks")
            data = b"".join(upload.chunks[i] for i in range(upload.count))
            digest = hashlib.sha256(data).hexdigest()
            if digest != sha256.strip().lower():
                raise ValueError("Upload digest mismatch")
            name = upload.name
            original = PurePath(name)
            counter = 2
            while name in self._files:
                name = f"{original.stem} ({counter}){original.suffix}"
                counter += 1
            self._files[name] = (data, datetime.now(timezone.utc).isoformat())
            del self._pending[upload_id]
            return {"filename": name, "path": name, "size": len(data), "sha256": digest}
