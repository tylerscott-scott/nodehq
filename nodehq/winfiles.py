"""Windows path checks shared with the standard-library-only helper."""

from __future__ import annotations

import ctypes as ct
import ntpath
import os
import stat
from pathlib import Path, PureWindowsPath

WINDOWS = os.name == "nt"


def reserved(part: str) -> bool:
    if not WINDOWS:
        return False
    # A drive can reset a path even in the middle. Colons also name streams.
    if part.endswith((" ", ".")) or any(c in ':*?"<>|' or ord(c) < 32 for c in part):
        return True
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _final_path(fd: int) -> str | None:
    if os.name != "nt":
        return None
    import msvcrt
    from ctypes import wintypes as wt

    final = ct.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    final.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
    final.restype = wt.DWORD
    buffer = ct.create_unicode_buffer(32768)
    length = final(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
    if not 0 < length < len(buffer):
        raise OSError("Cannot verify opened path")
    return buffer.value


def _dos_path(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


def verify_opened_path(fd: int, expected: Path) -> None:
    # Compare to the original, already validated absolute name. Resolving it
    # again here would trust a junction substituted between check and open.
    actual = _final_path(fd)
    if actual is not None and _dos_path(actual) != _dos_path(str(expected)):
        raise ValueError("Unexpected opened path")
