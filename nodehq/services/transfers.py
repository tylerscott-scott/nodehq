from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from nodehq.security import check_upload_destination
from nodehq.services.v2_services import InvalidFilenameError, sanitize_filename

SPOOL_DIR_NAME = ".nodehq_transfers"
DEFAULT_CHUNK_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_SPOOL_BYTES = 10 * 1024 * 1024 * 1024
DEFAULT_MAX_ACTIVE = 10
DEFAULT_TTL_HOURS = 24

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_PART_RE = re.compile(r"^part-(\d{6})$")


class TransferError(Exception):
    def __init__(self, status: int, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.extra = extra

    def body(self) -> dict[str, Any]:
        return {"detail": self.detail, **self.extra}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def normalize_sha256(value: Any) -> str:
    if not isinstance(value, str) or not _SHA_RE.match(value.strip()):
        raise TransferError(400, "sha256 must be 64 hex characters")
    return value.strip().lower()


class TransferStore:
    """Resumable chunked uploads spooled under the shared-files root.

    Each session is a directory ``<root>/.nodehq_transfers/<id>`` holding
    ``manifest.json`` and one ``part-NNNNNN`` file per received chunk. Chunks
    are written to a temp file and renamed, so a dropped connection never
    leaves a half chunk marked as received. On ``complete`` the chunks are
    streamed in order, hashed, and the verified file is published into the
    share root under a collision-safe name.
    """

    def __init__(self, root: Path | str, *, chunk_bytes: int | None = None,
                 max_bytes: int | None = None, spool_bytes: int | None = None,
                 max_active: int | None = None, ttl_seconds: float | None = None,
                 spool_dir: Path | str | None = None) -> None:
        self.root = Path(root)
        self.chunk_bytes = chunk_bytes or _env_int("NODEHQ_TRANSFER_CHUNK_BYTES", DEFAULT_CHUNK_BYTES)
        self.max_bytes = max_bytes or _env_int("NODEHQ_TRANSFER_MAX_BYTES", DEFAULT_MAX_BYTES, 0)
        self.spool_bytes = spool_bytes or _env_int("NODEHQ_TRANSFER_SPOOL_BYTES", DEFAULT_SPOOL_BYTES)
        self.max_active = max_active or _env_int("NODEHQ_TRANSFER_MAX_ACTIVE", DEFAULT_MAX_ACTIVE)
        ttl_hours = _env_int("NODEHQ_TRANSFER_TTL_HOURS", DEFAULT_TTL_HOURS)
        self.ttl_seconds = ttl_seconds if ttl_seconds is not None else ttl_hours * 3600
        env_dir = os.environ.get("NODEHQ_TRANSFER_DIR", "").strip()
        self.spool = Path(spool_dir or env_dir or (self.root / SPOOL_DIR_NAME))
        self._lock = threading.RLock()

    def _check_spool(self) -> None:
        if self.spool.is_symlink():
            raise TransferError(403, "Transfer spool is not available")

    def _dir(self, transfer_id: str) -> Path:
        if not isinstance(transfer_id, str) or not _ID_RE.match(transfer_id):
            raise TransferError(404, "Transfer not found")
        self._check_spool()
        path = self.spool / transfer_id
        if path.is_symlink() or not path.is_dir() or not (path / "manifest.json").is_file():
            raise TransferError(404, "Transfer not found")
        return path

    @staticmethod
    def _part(directory: Path, index: int) -> Path:
        return directory / f"part-{index:06d}"

    @staticmethod
    def _read_manifest(directory: Path) -> dict[str, Any]:
        try:
            data = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TransferError(404, "Transfer not found") from exc
        if not isinstance(data, dict):
            raise TransferError(404, "Transfer not found")
        return data

    @staticmethod
    def _write_manifest(directory: Path, manifest: dict[str, Any]) -> None:
        tmp = directory / f"manifest.{secrets.token_hex(4)}.tmp"
        with open(tmp, "x", encoding="utf-8") as handle:
            json.dump(manifest, handle)
        os.replace(tmp, directory / "manifest.json")

    def _received(self, directory: Path, manifest: dict[str, Any]) -> list[int]:
        if manifest.get("state") == "complete":
            return list(range(manifest["num_chunks"]))
        found = []
        for name in os.listdir(directory):
            match = _PART_RE.match(name)
            if match and (directory / name).is_file():
                found.append(int(match.group(1)))
        return sorted(found)

    def _sessions(self) -> list[Path]:
        if not self.spool.is_dir() or self.spool.is_symlink():
            return []
        return [p for p in self.spool.iterdir() if _ID_RE.match(p.name) and p.is_dir() and not p.is_symlink()]

    def janitor(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        removed = 0
        with self._lock:
            for directory in self._sessions():
                try:
                    manifest = self._read_manifest(directory)
                    created = float(manifest.get("created", 0))
                except (TransferError, TypeError, ValueError):
                    created = directory.stat().st_mtime
                if now - created > self.ttl_seconds:
                    shutil.rmtree(directory, ignore_errors=True)
                    removed += 1
                    continue
                for child in directory.iterdir():
                    if child.name.endswith(".tmp"):
                        try:
                            if now - child.stat().st_mtime > self.ttl_seconds:
                                child.unlink()
                                removed += 1
                        except OSError:
                            pass
            if self.spool.is_dir() and not self.spool.is_symlink():
                for child in self.spool.iterdir():
                    if child.is_symlink() or _ID_RE.match(child.name):
                        continue
                    try:
                        if now - child.stat().st_mtime > self.ttl_seconds:
                            if child.is_dir():
                                shutil.rmtree(child, ignore_errors=True)
                            else:
                                child.unlink()
                            removed += 1
                    except OSError:
                        pass
        return removed

    def _usage(self) -> tuple[int, int]:
        active = 0
        reserved = 0
        for directory in self._sessions():
            try:
                manifest = self._read_manifest(directory)
            except TransferError:
                continue
            if manifest.get("state") != "complete":
                active += 1
                reserved += int(manifest.get("size", 0))
        return active, reserved

    def init(self, name: Any, size: Any, sha256: Any = None) -> dict[str, Any]:
        if type(size) is not int or size < 0:
            raise TransferError(400, "size must be a non-negative integer")
        if size > self.max_bytes:
            raise TransferError(413, "File exceeds the transfer size limit", max_bytes=self.max_bytes)
        try:
            safe_name = sanitize_filename(name if isinstance(name, str) else "")
        except InvalidFilenameError as exc:
            raise TransferError(400, "Invalid file name") from exc
        check_upload_destination(self.root, self.root / safe_name)
        client_sha = normalize_sha256(sha256) if sha256 is not None else None
        with self._lock:
            self._check_spool()
            self.janitor()
            self.root.mkdir(parents=True, exist_ok=True)
            self.spool.mkdir(mode=0o700, exist_ok=True)
            active, reserved = self._usage()
            if active >= self.max_active:
                raise TransferError(429, "Too many transfers in progress")
            if reserved + size > self.spool_bytes:
                raise TransferError(507, "Transfer spool is full")
            transfer_id = secrets.token_urlsafe(8)
            while (self.spool / transfer_id).exists():
                transfer_id = secrets.token_urlsafe(8)
            directory = self.spool / transfer_id
            directory.mkdir(mode=0o700)
            manifest = {
                "id": transfer_id, "name": safe_name, "size": size,
                "chunk_bytes": self.chunk_bytes,
                "num_chunks": (size + self.chunk_bytes - 1) // self.chunk_bytes,
                "created": time.time(), "state": "uploading",
                "sha256_client": client_sha, "chunks": {},
            }
            self._write_manifest(directory, manifest)
        return {"id": transfer_id, "name": safe_name, "chunk_bytes": self.chunk_bytes,
                "max_bytes": self.max_bytes, "received": []}

    def expected_chunk_bytes(self, transfer_id: str, index: int) -> int:
        with self._lock:
            manifest = self._read_manifest(self._dir(transfer_id))
        if type(index) is not int or not 0 <= index < manifest["num_chunks"]:
            raise TransferError(400, "Chunk index out of range")
        return min(manifest["chunk_bytes"], manifest["size"] - index * manifest["chunk_bytes"])

    def put_chunk(self, transfer_id: str, index: int, data: bytes, sha256: str | None = None) -> dict[str, Any]:
        with self._lock:
            directory = self._dir(transfer_id)
            manifest = self._read_manifest(directory)
            if manifest.get("state") == "complete":
                raise TransferError(409, "Transfer already complete")
            if type(index) is not int or not 0 <= index < manifest["num_chunks"]:
                raise TransferError(400, "Chunk index out of range")
            expected = min(manifest["chunk_bytes"], manifest["size"] - index * manifest["chunk_bytes"])
            if len(data) > expected:
                raise TransferError(413, "Chunk exceeds the negotiated size")
            if len(data) != expected:
                raise TransferError(400, "Chunk length does not match the negotiated size")
            digest = hashlib.sha256(data).hexdigest()
            if sha256 is not None and digest != normalize_sha256(sha256):
                raise TransferError(409, "Chunk checksum mismatch", error="chunk_sha256_mismatch",
                                    index=index, server_sha256=digest)
            part = self._part(directory, index)
            tmp = directory / f"part-{index:06d}.{secrets.token_hex(4)}.tmp"
            with open(tmp, "xb") as handle:
                handle.write(data)
            os.chmod(tmp, 0o600)
            os.replace(tmp, part)
            manifest.setdefault("chunks", {})[str(index)] = digest
            self._write_manifest(directory, manifest)
            received = self._received(directory, manifest)
            return {"id": transfer_id, "index": index, "sha256": digest,
                    "received_count": len(received), "received": received}

    def status(self, transfer_id: str) -> dict[str, Any]:
        with self._lock:
            directory = self._dir(transfer_id)
            manifest = self._read_manifest(directory)
            received = self._received(directory, manifest)
        have = set(received)
        done = manifest.get("state") == "complete"
        return {
            "id": transfer_id, "name": manifest["name"], "size": manifest["size"],
            "chunk_bytes": manifest["chunk_bytes"], "num_chunks": manifest["num_chunks"],
            "received": received,
            "missing": [] if done else [i for i in range(manifest["num_chunks"]) if i not in have],
            "done": done, "sha256": manifest.get("sha256"),
            "path": manifest.get("path"),
        }

    def _unique_destination(self, name: str) -> Path:
        base, ext = os.path.splitext(name)
        candidate = self.root / name
        counter = 2
        while os.path.lexists(candidate):
            candidate = self.root / f"{base} ({counter}){ext}"
            counter += 1
        return candidate

    def complete(self, transfer_id: str, sha256: Any, *, on_complete: Callable[[], None] | None = None) -> dict[str, Any]:
        expected = normalize_sha256(sha256)
        with self._lock:
            directory = self._dir(transfer_id)
            manifest = self._read_manifest(directory)
            if manifest.get("state") == "complete":
                if manifest.get("sha256") == expected:
                    return {"ok": True, "delivered": "queued", "id": transfer_id,
                            "path": manifest.get("path"), "size": manifest["size"],
                            "sha256": manifest["sha256"]}
                raise TransferError(409, "Transfer already complete")
            have = set(self._received(directory, manifest))
            missing = [i for i in range(manifest["num_chunks"]) if i not in have]
            if missing:
                raise TransferError(409, "Transfer is missing chunks", missing=missing)
            assembled = directory / f"assembled.{secrets.token_hex(4)}.tmp"
            digest = hashlib.sha256()
            size = 0
            try:
                with open(assembled, "xb") as out:
                    for i in range(manifest["num_chunks"]):
                        part = self._part(directory, i)
                        if part.is_symlink():
                            raise TransferError(409, "Chunk checksum mismatch", error="chunk_sha256_mismatch", index=i)
                        with open(part, "rb") as handle:
                            chunk_hash = hashlib.sha256()
                            while True:
                                block = handle.read(1024 * 1024)
                                if not block:
                                    break
                                size += len(block)
                                digest.update(block)
                                chunk_hash.update(block)
                                out.write(block)
                        recorded = manifest.get("chunks", {}).get(str(i))
                        if recorded and recorded != chunk_hash.hexdigest():
                            raise TransferError(409, "Chunk checksum mismatch", error="chunk_sha256_mismatch",
                                                index=i, server_sha256=chunk_hash.hexdigest())
                    out.flush()
                    os.fsync(out.fileno())
                server_sha = digest.hexdigest()
                if size != manifest["size"]:
                    raise TransferError(409, "Assembled size mismatch", error="size_mismatch")
                if server_sha != expected or (manifest.get("sha256_client") and manifest["sha256_client"] != expected):
                    raise TransferError(409, "File checksum mismatch", error="sha256_mismatch",
                                        server_sha256=server_sha)
                if self.root.is_symlink():
                    raise TransferError(403, "Shared folder is not available")
                try:
                    name = sanitize_filename(manifest.get("name"))
                except InvalidFilenameError as exc:
                    raise TransferError(400, "Invalid file name") from exc
                while True:
                    destination = self._unique_destination(name)
                    check_upload_destination(self.root, destination)
                    try:
                        os.link(assembled, destination)
                        break
                    except FileExistsError:
                        continue
                    except OSError:
                        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        try:
                            with os.fdopen(fd, "wb") as target, open(assembled, "rb") as source:
                                shutil.copyfileobj(source, target, 1024 * 1024)
                        except BaseException:
                            destination.unlink(missing_ok=True)
                            raise
                        break
            finally:
                assembled.unlink(missing_ok=True)
            for child in directory.iterdir():
                if _PART_RE.match(child.name):
                    child.unlink(missing_ok=True)
            manifest.update({"state": "complete", "sha256": server_sha, "path": destination.name,
                             "completed": time.time()})
            self._write_manifest(directory, manifest)
            if on_complete:
                on_complete()
            return {"ok": True, "delivered": "queued", "id": transfer_id, "path": destination.name,
                    "size": size, "sha256": server_sha}

    def cancel(self, transfer_id: str, *, on_cancel: Callable[[], None] | None = None) -> dict[str, Any]:
        with self._lock:
            directory = self._dir(transfer_id)
            manifest = self._read_manifest(directory)
            if manifest.get("state") == "complete":
                return {"ok": True, "done": True, "path": manifest["path"]}
            shutil.rmtree(directory)
            if on_cancel:
                on_cancel()
        return {"ok": True}
