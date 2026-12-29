from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import stat
from contextlib import ExitStack
from datetime import datetime, timezone
from functools import lru_cache
from importlib import metadata
from pathlib import Path
from typing import Any, BinaryIO

from nodehq import winfiles
from nodehq.security import (
    ConfigInspectionError, PathTraversalError, cached_config_checks, check_device_config,
    config_identity_changed, is_denied_path_segment, resolve_safe_path,
)

MAX_PREVIEW_BYTES = 128 * 1024
MAX_LIST_ENTRIES = 500
SKIP_NAMES = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules"}


def _format_rel(root: Path, target: Path) -> str:
    root_real = Path(os.path.realpath(str(root)))
    rel = target.relative_to(root_real)
    return "" if str(rel) == "." else rel.as_posix()


def list_directory(root: Path, rel_path: str = "", *, _retry: bool = True) -> dict[str, Any]:
    with cached_config_checks():
        result = _list_directory(root, rel_path)
        changed = config_identity_changed()
    if changed and _retry:
        return list_directory(root, rel_path, _retry=False)
    return result


def _list_directory(root: Path, rel_path: str = "") -> dict[str, Any]:
    target = resolve_safe_path(root, rel_path)
    if not target.exists():
        raise FileNotFoundError("Directory not found")
    if not target.is_dir():
        raise NotADirectoryError("Requested path is not a directory")

    entries: list[dict[str, Any]] = []
    base_rel = _format_rel(root, target)
    truncated = False
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if child.name in SKIP_NAMES or is_denied_path_segment(child.name):
            continue
        if len(entries) >= MAX_LIST_ENTRIES:
            truncated = True
            break
        try:
            child_rel = f"{base_rel}/{child.name}" if base_rel else child.name
            resolved_child = resolve_safe_path(root, child_rel)
            stat = resolved_child.stat()
        except (PathTraversalError, OSError):
            continue

        is_dir = resolved_child.is_dir()
        entries.append(
            {
                "name": child.name,
                "path": _format_rel(root, resolved_child),
                "is_dir": is_dir,
                "size": 0 if is_dir else stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )

    parts = [p for p in base_rel.split("/") if p]
    breadcrumbs = [{"label": "NodeHQ", "path": ""}]
    acc = []
    for part in parts:
        acc.append(part)
        breadcrumbs.append({"label": part, "path": "/".join(acc)})

    return {
        "root_name": Path(os.path.realpath(str(root))).name,
        "path": base_rel,
        "breadcrumbs": breadcrumbs,
        "entries": entries,
        "truncated": truncated,
    }


def preview_file(root: Path, rel_path: str) -> dict[str, Any]:
    if not rel_path.strip():
        raise FileNotFoundError("File path is required")
    target = resolve_safe_path(root, rel_path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError("File not found")

    mime, _ = mimetypes.guess_type(target.name)
    with open_shared_file(root, rel_path) as fh:
        size = os.fstat(fh.fileno()).st_size
        raw = fh.read(MAX_PREVIEW_BYTES + 1)
    truncated = len(raw) > MAX_PREVIEW_BYTES
    if truncated:
        raw = raw[:MAX_PREVIEW_BYTES]

    if b"\x00" in raw:
        return {
            "name": target.name,
            "path": _format_rel(root, target),
            "size": size,
            "mime": mime or "application/octet-stream",
            "is_binary": True,
            "truncated": truncated,
            "content": None,
        }

    text = raw.decode("utf-8", errors="replace")
    return {
        "name": target.name,
        "path": _format_rel(root, target),
        "size": size,
        "mime": mime or "text/plain",
        "is_binary": False,
        "truncated": truncated,
        "content": text,
    }


def open_shared_file(root: Path, rel_path: str) -> BinaryIO:
    return _open_verified(root, rel_path, packaged=False)


@lru_cache(maxsize=1)
def _wheel_hashes(root: Path) -> dict[Path, str] | None:
    """Use the installed wheel's RECORD for hard-linked package files."""
    try:
        dist = metadata.distribution("nodehq")
    except metadata.PackageNotFoundError:
        return None
    if not dist.read_text("RECORD") or dist.locate_file("nodehq/static") != root:
        return None  # Source checkout or editable install.
    return {entry.locate(): entry.hash.value for entry in dist.files or ()
            if entry.hash and entry.hash.mode == "sha256"}


def open_asset(root: Path, rel_path: str) -> BinaryIO:
    return _open_verified(root, rel_path, packaged=True)


def _check_asset(root: Path, target: Path, handle: BinaryIO, info: os.stat_result) -> None:
    try:
        check_device_config(target, info)
    except ConfigInspectionError:
        # Only independently verified wheel bytes can survive an ambiguous
        # config lookup. Never override a known config path or inode match.
        hashes = _wheel_hashes(root)
        if hashes is None:
            raise
    else:
        if info.st_nlink == 1:
            return
        hashes = _wheel_hashes(root)
        if hashes is None:
            return
    digest = hashlib.file_digest(handle, "sha256").digest()
    if hashes.get(target) != base64.urlsafe_b64encode(digest).decode().rstrip("="):
        raise PathTraversalError("Unverified packaged asset")
    handle.seek(0)


def _open_verified(root: Path, rel_path: str, *, packaged: bool) -> BinaryIO:
    """Pin each parent directory and verify the opened file descriptor before reading."""
    target = resolve_safe_path(root, rel_path, packaged=packaged)
    if not target.is_file():
        raise FileNotFoundError("File not found")
    if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        flags = os.O_RDONLY | os.O_NOFOLLOW
        with ExitStack() as parents:
            parts = target.relative_to(root.resolve()).parts
            parent = os.open(root, flags | os.O_DIRECTORY)
            parents.callback(os.close, parent)
            for part in parts[:-1]:
                parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                parents.callback(os.close, parent)
            fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=parent)
    else:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (not packaged and info.st_nlink != 1):
            raise PathTraversalError("Restricted file type or link count")
        try:
            winfiles.verify_opened_path(fd, target)
        except (OSError, ValueError) as exc:
            raise PathTraversalError("Cannot verify opened file") from exc
        if not packaged:
            check_device_config(target, info)
        handle = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    try:
        if packaged:
            _check_asset(root, target, handle, info)
        return handle
    except BaseException:
        handle.close()
        raise
