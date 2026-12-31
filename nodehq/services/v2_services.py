# v2_services.py
"""NodeHQ v2 backend helpers.

Components
----------
A) Wake-on-LAN: strict magic-packet building and allowlist-gated sending.
B) Read-only Blender render progress monitoring with an injectable clock.
C) Safe chunked NodeHQ uploads plus a move-to-trash helper.

Scope on purpose: the render monitor never writes anything, the upload
manager only writes inside its own root, and nothing here touches the
network unless the Wake-on-LAN default sender is used.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import errno
import hashlib
import threading
import json
import os
import re
import secrets
import shutil
import socket
import stat
import time
from typing import Any, Callable, Optional, Union

from nodehq.services.job_progress import progress

__all__ = [
    "NodeHQError",
    "MagicPacketError",
    "UnknownDeviceError",
    "InvalidFilenameError",
    "InvalidUploadIdError",
    "UploadNotFoundError",
    "PathEscapeError",
    "ChunkTooLargeError",
    "ChunkChecksumError",
    "UploadChecksumError",
    "MissingChunksError",
    "TrashError",
    "build_magic_packet",
    "send_wol",
    "inspect_render_progress",
    "sanitize_filename",
    "resolve_within_root",
    "move_to_trash",
    "ChunkedUploadManager",
    "DEFAULT_CHUNK_SIZE",
    "MAX_CHUNK_SIZE",
    "DEFAULT_MAX_FILE_SIZE",
    "STAGING_DIR_NAME",
    "TRASH_DIR_NAME",
]


# ---------------------------------------------------------------------------
# Shared error types
# ---------------------------------------------------------------------------


class NodeHQError(Exception):
    """Base class for every error raised by this module."""


class MagicPacketError(NodeHQError, ValueError):
    """The MAC address is not valid colon or hyphen form."""


class UnknownDeviceError(NodeHQError, LookupError):
    """The device id is not on the server-configured allowlist."""


class InvalidFilenameError(NodeHQError, ValueError):
    """The filename is not a safe bare filename."""


class InvalidUploadIdError(NodeHQError, ValueError):
    """The upload id is malformed (must be 32 lowercase hex characters)."""


class UploadNotFoundError(NodeHQError, LookupError):
    """The upload id does not match an upload in the staging area."""


class PathEscapeError(NodeHQError, ValueError):
    """A relative path tried to escape (or attack) its enclosing root."""


class ChunkTooLargeError(NodeHQError, ValueError):
    """A chunk exceeded the configured (and hard 4 MiB) size cap."""


class ChunkChecksumError(NodeHQError, ValueError):
    """A chunk's SHA-256 did not match the digest the client supplied."""


class UploadChecksumError(NodeHQError, ValueError):
    """The assembled file failed its declared size or SHA-256 check."""


class MissingChunksError(NodeHQError, LookupError):
    """The upload cannot be finished because some chunks never arrived."""


class TrashError(NodeHQError, ValueError):
    """The target cannot be moved to trash (not a plain file, protected, ...)."""


# ---------------------------------------------------------------------------
# A) Wake-on-LAN
# ---------------------------------------------------------------------------

_MAC_COLON_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_MAC_HYPHEN_RE = re.compile(r"^[0-9A-Fa-f]{2}(?:-[0-9A-Fa-f]{2}){5}$")
_MAC_LOOKS_LIKE_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")



def build_magic_packet(mac: str) -> bytes:
    """Build a 102-byte Wake-on-LAN magic packet.

    Exactly 6 x 0xFF followed by the 6-byte MAC repeated 16 times.

    Accepts only strict colon form (AA:BB:CC:DD:EE:FF) or strict hyphen
    form (AA-BB-CC-DD-EE-FF): one separator style throughout, six hex
    pairs. Mixed separators, wrong lengths, non-hex characters, empty
    strings and non-string inputs are all rejected.
    """
    if not isinstance(mac, str):
        raise MagicPacketError(
            f"MAC address must be a string, got {type(mac).__name__}"
        )
    if _MAC_COLON_RE.match(mac):
        hex_digits = mac.replace(":", "")
    elif _MAC_HYPHEN_RE.match(mac):
        hex_digits = mac.replace("-", "")
    else:
        raise MagicPacketError(
            "MAC address must be colon form AA:BB:CC:DD:EE:FF or hyphen form "
            f"AA-BB-CC-DD-EE-FF, got {mac!r}"
        )
    mac_bytes = bytes.fromhex(hex_digits)
    return b"\xff" * 6 + mac_bytes * 16


def _default_udp_sender(packet: bytes, address: tuple) -> None:
    """Send one datagram on a broadcast-enabled UDP socket, then close it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, address)
    finally:
        sock.close()


def validate_device_id(device_id: str) -> None:
    if not isinstance(device_id, str) or not device_id:
        raise UnknownDeviceError(
            f"device id must be a string, got {type(device_id).__name__}"
        )
    if _MAC_LOOKS_LIKE_RE.match(device_id):
        raise UnknownDeviceError(
            "pass the allowlisted device id, not a raw MAC address"
        )
    if "/" in device_id or "\\" in device_id or ".." in device_id:
        raise UnknownDeviceError(
            f"unknown device id: {device_id!r} is not on the allowlist"
        )


def send_wol(
    device_id: str,
    allowlist: dict,
    *,
    sender: Optional[Union[Callable[[bytes, tuple], None], Any]] = None,
    broadcast: str = "255.255.255.255",
    port: int = 9,
) -> dict:
    """Wake one allowlisted device; never accept a raw MAC from the client.

    device_id is looked up strictly against the server-configured
    allowlist dict mapping device id -> MAC. Raw MAC strings, path-like
    strings and non-strings are rejected before anything is sent.

    sender is injectable so tests never touch the network: a callable
    sender(packet, address) or an object exposing .send(packet, address).
    The default opens a UDP socket, sets SO_BROADCAST, sends to
    (broadcast, port) and closes the socket.
    """
    if not isinstance(allowlist, dict):
        raise TypeError("allowlist must be a dict mapping device id -> MAC")
    validate_device_id(device_id)
    mac = allowlist.get(device_id)
    if mac is None:
        raise UnknownDeviceError(f"unknown device id: {device_id!r}")
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise ValueError(f"port must be an integer in 1-65535, got {port!r}")
    packet = build_magic_packet(mac)
    address = (broadcast, port)
    if sender is None:
        sender = _default_udp_sender
    if callable(sender):
        sender(packet, address)
    else:
        sender.send(packet, address)
    return {
        "device_id": device_id,
        "bytes_sent": len(packet),
        "address": address,
        "mac": mac,
    }


# ---------------------------------------------------------------------------
# B) Read-only Blender render monitor
# ---------------------------------------------------------------------------

_FRAME_EXTENSIONS = frozenset({".png", ".exr"})
_IGNORED_DIR_NAMES = frozenset({".nodehq_trash", ".nodehq_staging"})
_LOG_TAIL_BYTES = 8192
_LOG_TAIL_LINES = 10


def _as_timestamp(now) -> float:
    """Accept None (wall clock), a callable, or a plain timestamp."""
    if now is None:
        return time.time()
    if callable(now):
        return float(now())
    return float(now)


def _collect_frame_mtimes(frames_dir: str) -> list:
    """Return mtimes of regular .png/.exr files in frames_dir and nested folders.

    Read-only. Hidden directories (names starting with '.') and the trash /
    staging folders are skipped, and symlinks are never followed, so a link
    pointing outside the render tree is simply ignored.
    """
    mtimes = []
    stack = [frames_dir]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.name in _IGNORED_DIR_NAMES:
                continue
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                mtime = entry.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
            if os.path.splitext(entry.name)[1].lower() in _FRAME_EXTENSIONS:
                mtimes.append(mtime)
    return mtimes


def _average_frame_seconds(mtimes, recent_window: Optional[int]) -> Optional[float]:
    """Average of consecutive mtime deltas, newest-anchored.

    With recent_window set, only the last N frames (N + 1 timestamps,
    N deltas) are averaged, so a long stall earlier in the render does
    not drag the estimate. Needs at least 2 timestamps; else None.
    """
    if len(mtimes) < 2:
        return None
    ordered = sorted(mtimes)
    if recent_window is not None:
        ordered = ordered[-(recent_window + 1):]
    deltas = [b - a for a, b in zip(ordered, ordered[1:])]
    if not deltas:
        return None
    return sum(deltas) / len(deltas)


def _read_log_tail(
    log_file,
    max_bytes: int = _LOG_TAIL_BYTES,
    max_lines: int = _LOG_TAIL_LINES,
) -> Optional[str]:
    """Read-only tail of an optional render log; None when unusable."""
    if not log_file:
        return None
    partial = False
    try:
        size = os.path.getsize(log_file)
        with open(log_file, "rb") as handle:
            if size > max_bytes:
                handle.seek(-max_bytes, os.SEEK_END)
                partial = True
            data = handle.read(max_bytes)
    except OSError:
        return None
    lines = data.decode("utf-8", errors="replace").splitlines()
    if partial and len(lines) > 1:
        lines = lines[1:]  # drop the fragment cut mid-line
    return "\n".join(lines[-max_lines:])


def inspect_render_progress(
    frames_dir: str,
    total_frames: int,
    log_file: Optional[str] = None,
    *,
    now=None,
    stale_after_seconds: float = 600.0,
    recent_window: Optional[int] = None,
    log_tail_bytes: int = _LOG_TAIL_BYTES,
    log_tail_lines: int = _LOG_TAIL_LINES,
) -> dict:
    """Read-only render progress snapshot for a Blender frame directory.

    Counts rendered frames (regular .png/.exr files directly in
    frames_dir, case-insensitive; subdirectories, other files and
    symlinks are ignored), derives average seconds per frame from frame
    mtimes, and reports:

      frames_done, frames_total, percent (0-100, capped),
      avg_seconds_per_frame (None with fewer than 2 frames),
      eta_seconds (remaining * avg; 0.0 when complete; None if unknown),
      status: "idle" | "rendering" | "complete",
      last_frame_mtime, log_tail (last lines of the optional log).

    now is injectable for deterministic tests: None (wall clock), a
    callable returning the current timestamp, or a timestamp number.
    total_frames must be a positive integer; anything else raises
    ValueError. A missing frames_dir reads as zero frames. Never writes
    or deletes anything, never touches the GPU.
    """
    if (
        not isinstance(total_frames, int)
        or isinstance(total_frames, bool)
        or total_frames <= 0
    ):
        raise ValueError(
            f"total_frames must be a positive integer, got {total_frames!r}"
        )
    if stale_after_seconds < 0:
        raise ValueError("stale_after_seconds must not be negative")
    if recent_window is not None and (
        not isinstance(recent_window, int)
        or isinstance(recent_window, bool)
        or recent_window < 1
    ):
        raise ValueError("recent_window must be None or a positive integer")

    now_ts = _as_timestamp(now)
    if os.path.isdir(frames_dir):
        mtimes = _collect_frame_mtimes(frames_dir)
    else:
        mtimes = []  # a missing render dir reads as "no frames yet"

    frames_done = len(mtimes)
    if frames_done:
        avg = _average_frame_seconds(mtimes, recent_window)
        last_mtime = max(mtimes)
    else:
        avg = None
        last_mtime = None

    remaining = max(0, total_frames - frames_done)
    if frames_done >= total_frames:
        status = "complete"
        eta_seconds = 0.0
    elif frames_done == 0 or last_mtime is None:
        status = "idle"
        eta_seconds = None
    elif (now_ts - last_mtime) >= stale_after_seconds:
        status = "idle"  # frames exist but nothing new for a while
        eta_seconds = None
    else:
        status = "rendering"
        eta_seconds = None if avg is None else remaining * avg

    percent = min(100.0, (frames_done / total_frames) * 100.0)
    activity = (progress(last_mtime, now_ts, stale_after_seconds)
                if last_mtime is not None and remaining else {})
    return {
        **activity,
        "frames_done": frames_done,
        "frames_total": total_frames,
        "percent": round(percent, 1),
        "avg_seconds_per_frame": avg,
        "eta_seconds": eta_seconds,
        "status": status,
        "last_frame_mtime": last_mtime,
        "log_tail": _read_log_tail(log_file, log_tail_bytes, log_tail_lines),
    }


# ---------------------------------------------------------------------------
# C) Safe chunked NodeHQ uploads and move-to-trash
# ---------------------------------------------------------------------------

DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024
MAX_CHUNK_SIZE = 4 * 1024 * 1024
DEFAULT_MAX_FILE_SIZE = 256 * 1024**2
STAGING_DIR_NAME = ".nodehq_staging"
TRASH_DIR_NAME = ".nodehq_trash"

_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def sanitize_filename(filename: str) -> str:
    """Return a bare, safe filename or raise InvalidFilenameError.

    Rejects path separators, "..", NUL bytes, empty and dot-only names.
    The returned name has no directory component left to exploit.
    """
    # Settings load the WoL helpers in this module during startup.
    from nodehq.security import is_denied_path_segment

    if not isinstance(filename, str):
        raise InvalidFilenameError(
            f"filename must be a string, got {type(filename).__name__}"
        )
    if "\x00" in filename:
        raise InvalidFilenameError("filename contains a NUL byte")
    if "/" in filename or "\\" in filename:
        raise InvalidFilenameError(
            f"filename must not contain path separators: {filename!r}"
        )
    stripped = filename.strip()
    if not stripped:
        raise InvalidFilenameError("filename must not be empty")
    if not stripped.strip(". "):
        raise InvalidFilenameError(
            f"filename must contain a real name: {filename!r}"
        )
    if is_denied_path_segment(filename) or (stripped != filename and is_denied_path_segment(stripped)):
        raise InvalidFilenameError("Restricted upload filename")
    return stripped


def _normalize_sha256(value, what: str = "sha256") -> str:
    """Validate a SHA-256 hex string and return it lowercase."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a hex string, got {type(value).__name__}")
    normalized = value.strip().lower()
    if not _SHA256_RE.match(normalized):
        raise ValueError(f"{what} must be 64 hex characters, got {value!r}")
    return normalized


def _safe_join(root, relative_path: str):
    """Return (candidate, resolved) for a path that must stay inside root.

    Raises PathEscapeError for NUL bytes, absolute paths, ".." traversal
    and symlinks that resolve outside the root (checked with os.path
    .realpath + os.path.commonpath). An empty path or "." is allowed and
    resolves to the root itself, for listing-style use; writes still
    never target the root through the upload and trash APIs.
    """
    if not isinstance(relative_path, str):
        raise TypeError(
            f"relative path must be a string, got {type(relative_path).__name__}"
        )
    if "\x00" in relative_path:
        raise PathEscapeError("relative path contains a NUL byte")
    root_real = os.path.realpath(os.fspath(root))
    if relative_path in ("", "."):
        return root_real, root_real
    if os.path.isabs(relative_path):
        raise PathEscapeError(f"absolute paths are not allowed: {relative_path!r}")
    normalized = os.path.normpath(relative_path)
    if normalized == ".." or normalized.startswith(".." + os.sep):
        raise PathEscapeError(f"path traversal is not allowed: {relative_path!r}")
    candidate = os.path.join(root_real, normalized)
    resolved = os.path.realpath(candidate)
    try:
        inside = os.path.commonpath([root_real, resolved]) == root_real
    except ValueError:  # e.g. different drives on Windows
        inside = False
    if not inside:
        raise PathEscapeError(f"path escapes the root: {relative_path!r}")
    return candidate, resolved


def resolve_within_root(root, relative_path: str) -> str:
    """Resolve a relative path inside root, refusing any escape.

    Returns the fully resolved real path. Blocks ".." traversal, absolute
    paths, NUL bytes and symlink escapes; the root itself is allowed
    ("." or "") for listing-style use.
    """
    _candidate, resolved = _safe_join(root, relative_path)
    return resolved


def _unique_destination(directory: str, filename: str) -> str:
    """Collision-safe destination: "name (2).ext", "name (3).ext", ..."""
    base, ext = os.path.splitext(filename)
    candidate = os.path.join(directory, filename)
    counter = 2
    while os.path.lexists(candidate):
        candidate = os.path.join(directory, f"{base} ({counter}){ext}")
        counter += 1
    return candidate


def _publish_upload(assembled: str, destination: str) -> None:
    try:
        os.link(assembled, destination)
        return
    except OSError as exc:
        if exc.errno not in {errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP}:
            raise

    # Some share filesystems lack hard links. Exclusive creation still lets
    # the caller retry a name collision without overwriting another upload.
    with open(assembled, "rb") as source:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
        except BaseException:
            os.unlink(destination)
            raise


# Bounded stripes also serialize managers sharing a root on platforms without flock.
_LOCKS = [threading.RLock() for _ in range(64)]


@contextmanager
def _directory_lock(directory: str):
    with _LOCKS[hash(directory) % len(_LOCKS)]:
        if os.name != "posix":
            yield
            return
        import fcntl
        try:
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            raise UploadNotFoundError("Upload directory unavailable") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


class ChunkedUploadManager:
    """Resumable chunked uploads staged safely inside a share root.

    Chunks land in a hidden staging directory (``.nodehq_staging``)
    keyed by a random 32-hex-character upload id, and the finished file
    moves into the share root only after the full-file SHA-256 (and the
    declared size) verify. Chunk size is hard-capped at 4 MiB and every
    id, filename and chunk index is validated before any byte is written.
    """

    def __init__(
        self,
        nodehq_root,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_file_size: int = DEFAULT_MAX_FILE_SIZE,
        staging_quota: int = 1024**3,
        ttl_seconds: int = 1800,
    ):
        root = os.fspath(nodehq_root)
        if (
            not isinstance(chunk_size, int)
            or isinstance(chunk_size, bool)
            or chunk_size <= 0
        ):
            raise ValueError(
                f"chunk_size must be a positive integer, got {chunk_size!r}"
            )
        if chunk_size > MAX_CHUNK_SIZE:
            raise ValueError(
                f"chunk_size may not exceed {MAX_CHUNK_SIZE} bytes (4 MiB), "
                f"got {chunk_size}"
            )
        if (
            not isinstance(max_file_size, int)
            or isinstance(max_file_size, bool)
            or max_file_size < 0
        ):
            raise ValueError(
                f"max_file_size must be a non-negative integer, got {max_file_size!r}"
            )
        if not os.path.isdir(root):
            raise FileNotFoundError(f"nodehq root does not exist: {root}")
        self.staging_quota = staging_quota
        self.ttl_seconds = ttl_seconds
        self.root = os.path.abspath(root)
        self.chunk_size = chunk_size
        self.max_file_size = max_file_size
        self.staging_dir = os.path.join(self.root, STAGING_DIR_NAME)

    # -- internal helpers -----------------------------------------------------

    @property
    def trash_dir(self) -> str:
        return os.path.join(self.root, TRASH_DIR_NAME)

    @staticmethod
    def _validate_upload_id(upload_id) -> None:
        if not isinstance(upload_id, str) or not _UPLOAD_ID_RE.fullmatch(upload_id):
            raise InvalidUploadIdError(
                "upload id must be 32 lowercase hex characters"
            )

    def _upload_dir(self, upload_id: str) -> str:
        self._validate_upload_id(upload_id)
        path = os.path.join(self.staging_dir, upload_id)
        if os.path.islink(self.staging_dir) or os.path.islink(path) or not os.path.isdir(path):
            raise UploadNotFoundError(f"unknown upload id: {upload_id}")
        return path

    @staticmethod
    def _write_meta(upload_dir: str, meta: dict) -> None:
        path = os.path.join(upload_dir, "meta.json")
        tmp_path = path + ".tmp"
        with open(tmp_path, "x", encoding="utf-8") as handle:
            json.dump(meta, handle)
        os.replace(tmp_path, path)

    def _load_meta(self, upload_id: str) -> dict:
        upload_dir = self._upload_dir(upload_id)
        try:
            with open(
                os.path.join(upload_dir, "meta.json"), encoding="utf-8"
            ) as handle:
                return json.load(handle)
        except (OSError, ValueError) as exc:
            raise UploadNotFoundError(
                f"upload {upload_id} has no readable metadata"
            ) from exc

    @staticmethod
    def _received_indexes(upload_dir: str) -> list:
        received = []
        for name in os.listdir(upload_dir):
            if name.endswith(".part"):
                stem = name[: -len(".part")]
                if stem.isdigit():
                    received.append(int(stem))
        received.sort()
        return received

    # -- upload lifecycle -------------------------------------------------------

    @staticmethod
    def _reservation(meta: dict) -> int:
        # Reserve space for assembly and staging, including small-file allocation overhead.
        return 2 * meta["total_size"] + 4096 * (meta["num_chunks"] + 3)

    def _reserved_bytes(self) -> int:
        reserved = 0
        for entry in Path(self.staging_dir).iterdir():
            if not _UPLOAD_ID_RE.fullmatch(entry.name) or entry.is_symlink():
                continue
            try:
                if time.time() - entry.stat().st_mtime > self.ttl_seconds:
                    with _directory_lock(str(entry)):
                        if time.time() - entry.stat().st_mtime > self.ttl_seconds:
                            shutil.rmtree(entry)
                            continue
                reserved += self._reservation(self._load_meta(entry.name))
            except (UploadNotFoundError, FileNotFoundError):
                continue  # Finished concurrently, or incomplete metadata from a crash.
        return reserved

    def init_upload(self, filename: str, total_size: int, sha256: Optional[str] = None,
                    *, chunk_size: int | None = None) -> str:
        from nodehq.security import check_upload_destination

        safe_name = sanitize_filename(filename)
        check_upload_destination(Path(self.root), Path(self.root) / safe_name)
        size = self.chunk_size if chunk_size is None else chunk_size
        if type(size) is not int or not 1 <= size <= MAX_CHUNK_SIZE:
            raise ValueError(f"chunk_size must be an integer between 1 and {MAX_CHUNK_SIZE}")
        if type(total_size) is not int or not 0 <= total_size <= self.max_file_size:
            raise ValueError("Invalid total_size")
        meta = {
            "filename": safe_name, "total_size": total_size, "chunk_size": size,
            "num_chunks": (total_size + size - 1) // size,
            "expected_sha256": None if sha256 is None else _normalize_sha256(sha256),
        }
        if os.path.islink(self.staging_dir):
            raise PathEscapeError("Symlinked staging directory")
        os.makedirs(self.staging_dir, mode=0o700, exist_ok=True)
        with _directory_lock(self.staging_dir):
            if self._reserved_bytes() + self._reservation(meta) > self.staging_quota:
                raise ValueError("Staging quota exceeded")
            uid = secrets.token_hex(16)
            directory = os.path.join(self.staging_dir, uid)
            os.mkdir(directory, 0o700)
            self._write_meta(directory, meta)
        return uid

    def chunk_limit(self, upload_id: str, index: int) -> int:
        meta = self._load_meta(upload_id)
        if type(index) is not int or not 0 <= index < meta["num_chunks"]:
            raise ValueError("Invalid chunk index")
        return min(meta["chunk_size"], meta["total_size"] - index * meta["chunk_size"])

    def put_chunk(
        self,
        upload_id: str,
        index: int,
        data: bytes,
        sha256: Optional[str] = None,
    ) -> dict:
        """Store one resumable chunk by index, verifying its digest if given.

        An oversized chunk or a checksum mismatch stores nothing. The
        same index may be re-sent to replace a partial write.
        """
        with _directory_lock(self._upload_dir(upload_id)):
            return self._store_chunk(upload_id, index, data, sha256)

    def _store_chunk(self, upload_id, index, data, sha256):
        limit = self.chunk_limit(upload_id, index)
        if len(data) > limit:
            raise ChunkTooLargeError("Chunk exceeds negotiated size")
        if len(data) != limit:
            raise ValueError("Chunk length does not match the negotiated size")
        if sha256 is not None:
            digest = hashlib.sha256(data).hexdigest()
            if digest != _normalize_sha256(sha256, what="chunk sha256"):
                raise ChunkChecksumError(
                    f"chunk {index} digest {digest} does not match the "
                    "expected value"
                )
        upload_dir = self._upload_dir(upload_id)
        chunk_path = os.path.join(upload_dir, f"{index}.part")
        tmp_path = chunk_path + ".tmp"
        with open(tmp_path, "xb") as handle:
            handle.write(data)
        os.replace(tmp_path, chunk_path)
        return {"upload_id": upload_id, "index": index, "bytes": len(data)}

    def status(self, upload_id: str) -> dict:
        """Report received chunk indexes so a client can resume."""
        meta = self._load_meta(upload_id)
        received = self._received_indexes(self._upload_dir(upload_id))
        have = set(received)
        missing = [
            i for i in range(meta["num_chunks"]) if i not in have
        ]
        return {
            "upload_id": upload_id,
            "filename": meta["filename"],
            "total_size": meta["total_size"],
            "chunk_size": meta["chunk_size"],
            "num_chunks": meta["num_chunks"],
            "received": received,
            "missing": missing,
            "complete": not missing,
        }

    def complete(self, upload_id: str, sha256: str) -> dict:
        """Assemble chunks in order, verify size + SHA-256, then publish.

        Missing chunks raise MissingChunksError; a size or digest
        mismatch raises UploadChecksumError and leaves nothing in the
        share root (the staged chunks survive for a corrected retry).
        On success the file lands in the root under a collision-safe
        name and the staging directory is removed.
        """
        with _directory_lock(self._upload_dir(upload_id)):
            return self._complete(upload_id, sha256)

    def _complete(self, upload_id, sha256):
        from nodehq.security import check_upload_destination

        meta = self._load_meta(upload_id)
        expected = _normalize_sha256(sha256)
        upload_dir = self._upload_dir(upload_id)
        num_chunks = meta["num_chunks"]
        have = set(self._received_indexes(upload_dir))
        if any(i not in have for i in range(num_chunks)):
            raise MissingChunksError("Upload is missing chunks")
        assembled = os.path.join(upload_dir, "assembled.tmp")
        digest = hashlib.sha256()
        size = 0
        try:
            with open(assembled, "xb") as out:
                for i in range(num_chunks):
                    chunk_path = os.path.join(upload_dir, f"{i}.part")
                    with open(chunk_path, "rb") as chunk_handle:
                        while True:
                            block = chunk_handle.read(1024 * 1024)
                            if not block:
                                break
                            size += len(block)
                            digest.update(block)
                            out.write(block)
            if size != meta["total_size"]:
                raise UploadChecksumError(
                    f"assembled size {size} does not match the declared "
                    f"{meta['total_size']} bytes"
                )
            if digest.hexdigest() != expected:
                raise UploadChecksumError(
                    f"assembled digest {digest.hexdigest()} does not match "
                    "the expected value"
                )
            if meta.get("expected_sha256") and meta["expected_sha256"] != expected:
                raise UploadChecksumError("Digest differs from upload initialization")
            name = sanitize_filename(meta["filename"])
            while True:
                destination = _unique_destination(self.root, name)
                check_upload_destination(Path(self.root), Path(destination))
                try:
                    _publish_upload(assembled, destination)
                except FileExistsError:
                    continue
                break
        finally:
            if os.path.exists(assembled):
                try:
                    os.remove(assembled)
                except OSError:
                    pass
        shutil.rmtree(upload_dir, ignore_errors=True)
        return {
            "filename": os.path.basename(destination),
            "path": os.path.basename(destination),
            "size": size,
            "sha256": digest.hexdigest(),
        }

    def move_to_trash(self, relative_path: str) -> str:
        """Move one file from this share into its trash folder."""
        return move_to_trash(self.root, relative_path)


def move_to_trash(nodehq_root, relative_path: str) -> str:
    """Move one regular file into ``.nodehq_trash/`` inside the root.

    Nothing is permanently deleted: the file is renamed into the trash
    folder under a collision-safe name. Refuses directories (no
    recursive moves), symlinks (including symlink escapes), the trash
    folder itself and anything inside it, the root itself, and any path
    that escapes the root. Returns the trash path.
    """
    root = os.fspath(nodehq_root)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"nodehq root does not exist: {root}")
    candidate, resolved = _safe_join(root, relative_path)
    root_real = os.path.realpath(root)
    trash_dir = os.path.join(root_real, TRASH_DIR_NAME)
    if resolved == root_real:
        raise TrashError("cannot move the share root itself to trash")
    if resolved == trash_dir or resolved.startswith(trash_dir + os.sep):
        raise TrashError("cannot move the trash folder or its contents to trash")
    try:
        entry_stat = os.lstat(candidate)
    except FileNotFoundError:
        raise FileNotFoundError(f"no such file: {relative_path!r}") from None
    if stat.S_ISLNK(entry_stat.st_mode):
        raise TrashError(f"refusing to trash a symlink: {relative_path!r}")
    if not stat.S_ISREG(entry_stat.st_mode):
        raise TrashError(f"only regular files can be trashed: {relative_path!r}")
    os.makedirs(trash_dir, mode=0o700, exist_ok=True)
    destination = _unique_destination(trash_dir, os.path.basename(resolved))
    os.rename(resolved, destination)
    return destination
